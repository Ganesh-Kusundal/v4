import { useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Calculator,
  CandlestickChart as CandlestickIcon,
  Eye,
  PlayCircle,
  RotateCcw,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import {
  formatInr,
  MAX_WATCHLIST_CAP,
  type IntradayComputedPayload,
  type IntradayEdgeState,
  type IntradayOrderProposal,
  type IntradayProductMode,
  type PositionPlan,
  type StockCandidate,
} from "@/lib/intradayEdge";
import { cn } from "@/lib/utils";

interface WatchlistSizerTabProps {
  state: IntradayEdgeState;
  computed: IntradayComputedPayload;
  onUpdatePositionPlan: (id: string, nextPlan: PositionPlan) => void;
  onProposeTrade: (id: string) => Promise<IntradayOrderProposal | null>;
  onConfirmTrade: (token: string) => Promise<boolean>;
  onCancelTrade: (id: string) => void;
  onRemoveFromWatchlist: (id: string) => void;
  onDailyResetWatchlist: () => void;
  onNavigateTab: (tab: "routine" | "filter" | "watchlist" | "journal") => void;
  onSelectChartSymbol?: (symbol: string) => void;
}

export function WatchlistSizerTab({
  state,
  computed,
  onUpdatePositionPlan,
  onProposeTrade,
  onConfirmTrade,
  onCancelTrade,
  onRemoveFromWatchlist,
  onDailyResetWatchlist,
  onNavigateTab,
  onSelectChartSymbol,
}: WatchlistSizerTabProps) {
  const watchlist = state.candidates.filter(
    (c) => c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE",
  );
  const monitorOnly = watchlist.filter((c) => c.status === "FINAL_WATCHLIST");
  const activeTrades = watchlist.filter((c) => c.status === "ACTIVE_TRADE");
  const guardrails = computed.guardrails;
  const [proposalById, setProposalById] = useState<Record<string, IntradayOrderProposal>>({});

  const handlePlanFieldChange = (
    candidate: StockCandidate,
    patch: Partial<{
      totalCapital: number;
      maxRiskPct: number;
      plannedEntry: number;
      plannedStopLoss: number;
      plannedTarget: number;
      side: "LONG" | "SHORT";
      productMode: IntradayProductMode;
      keyLevelsNote: string;
    }>,
  ) => {
    const prev = candidate.positionPlan;
    onUpdatePositionPlan(candidate.id, {
      ...prev,
      totalCapital: patch.totalCapital ?? prev.totalCapital,
      maxRiskPct: patch.maxRiskPct ?? prev.maxRiskPct,
      plannedEntry: patch.plannedEntry ?? prev.plannedEntry,
      plannedStopLoss: patch.plannedStopLoss ?? prev.plannedStopLoss,
      plannedTarget: patch.plannedTarget !== undefined ? patch.plannedTarget : prev.plannedTarget,
      side: patch.side ?? prev.side ?? "LONG",
      productMode: patch.productMode ?? prev.productMode,
      keyLevelsNote: patch.keyLevelsNote ?? prev.keyLevelsNote,
    });
  };

  return (
    <div className="space-y-5">
      {/* Top Watchlist Cap & Daily Dynamic Reset Control */}
      <section className="rounded-lg border border-border/70 bg-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="flex items-center gap-2 text-sm font-semibold text-foreground">
              <Calculator className="h-4 w-4 text-primary" aria-hidden="true" />
              <span>Dynamic Watchlist (Hard Cap: 3–5 Stocks) &amp; Risk-First Sizer</span>
            </h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Being on the watchlist is <strong>Monitor Only</strong> — wait for your entry trigger and lock rupee risk before taking any position.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={cn(
                "rounded border px-2.5 py-1 font-mono text-xs font-semibold tabular-nums",
                watchlist.length >= MAX_WATCHLIST_CAP
                  ? "border-warning/40 bg-warning/10 text-warning"
                  : "border-border bg-background text-foreground",
              )}
            >
              {watchlist.length} / {MAX_WATCHLIST_CAP} Slots Used
            </span>
            <button
              type="button"
              onClick={onDailyResetWatchlist}
              className="inline-flex items-center gap-1.5 rounded-md border border-border bg-background px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-muted hover:text-foreground"
              title="Rule #7: Archive today's watchlist to avoid trading a static list of favorite stocks"
            >
              <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Daily Reset &amp; Archive</span>
            </button>
          </div>
        </div>

        {/* Status Separation Strip */}
        <div className="mt-3 grid grid-cols-1 gap-2.5 border-t border-border/60 pt-3 sm:grid-cols-3">
          <div className="rounded-md border border-border/60 bg-background/60 p-2.5">
            <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <Eye className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
              <span>Watchlist (Monitor Only)</span>
            </div>
            <div className="mt-1 font-mono text-base font-semibold tabular-nums text-foreground">
              {monitorOnly.length} stocks
            </div>
          </div>
          <div className="rounded-md border border-success/35 bg-success/5 p-2.5">
            <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <PlayCircle className="h-3.5 w-3.5 text-success" aria-hidden="true" />
              <span>Active Trade (Strategy Triggered)</span>
            </div>
            <div className="mt-1 font-mono text-base font-semibold tabular-nums text-success">
              {activeTrades.length} active
            </div>
          </div>
          <div className="rounded-md border border-border/60 bg-background/60 p-2.5">
            <div className="text-[11px] text-muted-foreground">Archived Sessions (Rule #7)</div>
            <div className="mt-1 font-mono text-xs text-foreground truncate">
              {state.archivedDays.length > 0
                ? `${state.archivedDays[0].date}: ${state.archivedDays[0].symbols.join(", ")}`
                : "No prior archived watchlists"}
            </div>
          </div>
        </div>
      </section>

      {/* Smart Behavioral Guardrail Alerts */}
      {guardrails.length > 0 && (
        <section aria-label="Behavioral guardrail alerts" className="space-y-2">
          {guardrails.map((alert) => (
            <div
              key={alert.id}
              role="alert"
              className={cn(
                "flex items-start gap-2.5 rounded-lg border p-3 text-xs",
                alert.severity === "danger"
                  ? "border-danger/45 bg-danger/10 text-foreground"
                  : "border-warning/45 bg-warning/10 text-foreground",
              )}
            >
              {alert.severity === "danger" ? (
                <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-hidden="true" />
              ) : (
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
              )}
              <div>
                <span className="font-semibold">{alert.rule}: </span>
                <span className="text-muted-foreground">{alert.message}</span>
              </div>
            </div>
          ))}
        </section>
      )}

      {/* Watchlist Cards + Live Position Sizer */}
      {watchlist.length === 0 ? (
        <div className="rounded-lg border border-border/70 bg-card p-10 text-center space-y-3">
          <p className="text-sm font-medium text-foreground">
            Your Final Watchlist is currently empty (0 / 5).
          </p>
          <p className="text-xs text-muted-foreground">
            Qualify stocks through the 5-Point Filter Funnel first — or stay in cash if no candidate clears all 5 gates today.
          </p>
          <button
            type="button"
            onClick={() => onNavigateTab("filter")}
            className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3.5 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90"
          >
            <span>Go to 5-Point Filter Funnel</span>
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
      ) : (
        <div className="space-y-4">
          {watchlist.map((stock) => {
            const plan = stock.positionPlan;
            const isActiveTrade = stock.status === "ACTIVE_TRADE";
        const proposal = proposalById[stock.id];
            // Dynamic Volatility Scaling comparison: same rupee risk with 2x wider SL
            const doubleSlDistance = Number((plan.riskPerShare * 2).toFixed(2));
            const doubleSlQty =
              doubleSlDistance > 0 ? Math.floor(plan.maxRiskAmount / doubleSlDistance) : 0;

            return (
              <article
                key={stock.id}
                className={cn(
                  "rounded-lg border bg-card p-4 space-y-4",
                  isActiveTrade ? "border-success/50" : "border-border/70",
                )}
              >
                {/* Header with explicit Monitor Only vs Active Trade separation */}
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border/60 pb-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onSelectChartSymbol?.(stock.symbol)}
                      className="inline-flex items-center gap-1 font-mono text-sm font-bold text-foreground hover:text-primary hover:underline transition-colors"
                      title={`Open 5m candlestick chart for ${stock.symbol}`}
                    >
                      <CandlestickIcon className="h-3.5 w-3.5 text-primary/80 shrink-0" aria-hidden="true" />
                      <span>{stock.symbol}</span>
                    </button>
                    <span className="text-xs text-muted-foreground">{stock.sector}</span>
                    <span className="text-border">·</span>
                    <span className="font-mono text-xs text-muted-foreground">
                      ATR {stock.filters.volatility.atrPctOfPrice.toFixed(2)}%
                    </span>
                    <span
                      className={cn(
                        "rounded border px-2 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wide",
                        isActiveTrade
                          ? "border-success/40 bg-success/10 text-success"
                          : "border-primary/35 bg-primary/10 text-primary",
                      )}
                    >
                      {isActiveTrade
                        ? "Active Trade · Strategy Triggered"
                        : "Monitor Only · Wait for Strategy"}
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    {isActiveTrade ? (
                      <>
                        {stock.orderId ? (
                          <span className="font-mono text-[10px] text-muted-foreground">{stock.orderId}</span>
                        ) : null}
                        <button
                          type="button"
                          onClick={() => onCancelTrade(stock.id)}
                          className="rounded-md border border-border bg-background px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted"
                        >
                          Cancel order
                        </button>
                      </>
                    ) : proposal ? null : (
                      <button
                        type="button"
                        onClick={async () => {
                          const next = await onProposeTrade(stock.id);
                          if (next) setProposalById((prev) => ({ ...prev, [stock.id]: next }));
                        }}
                        className="rounded-md border border-success/40 bg-success/10 px-2.5 py-1 text-xs font-medium text-success transition-colors hover:bg-success/20"
                      >
                        Review trade
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => onRemoveFromWatchlist(stock.id)}
                      aria-label={`Remove ${stock.symbol} from watchlist`}
                      className="rounded-md border border-border/70 p-1.5 text-muted-foreground hover:border-danger/40 hover:text-danger"
                    >
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  </div>
                </div>

                {!isActiveTrade && proposal ? (
                  <div className="rounded-md border border-warning/40 bg-warning/10 p-3 text-xs text-foreground">
                    <div className="font-medium">
                      Confirm bracket: {plan.side === "SHORT" ? "SELL" : "BUY"} {proposal.summary.quantity} {proposal.summary.symbol} at limit{" "}
                      {formatInr(proposal.summary.entry, 2)} · SL {formatInr(proposal.summary.stopLoss, 2)} · Target{" "}
                      {formatInr(proposal.summary.target, 2)} · {proposal.summary.product}
                    </div>
                    <div className="mt-1 text-muted-foreground">
                      Nothing is submitted until you confirm. This review expires{" "}
                      {new Date(proposal.expiresAt).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}.
                    </div>
                    <div className="mt-2 flex gap-2">
                      <button
                        type="button"
                        onClick={async () => {
                          const ok = await onConfirmTrade(proposal.token);
                          if (ok) {
                            setProposalById((prev) => {
                              const next = { ...prev };
                              delete next[stock.id];
                              return next;
                            });
                          }
                        }}
                        className="rounded-md bg-success px-3 py-1 text-xs font-medium text-white transition-opacity hover:opacity-90"
                      >
                        Confirm order
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          setProposalById((prev) => {
                            const next = { ...prev };
                            delete next[stock.id];
                            return next;
                          })
                        }
                        className="rounded-md border border-border bg-card px-3 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted"
                      >
                        Dismiss
                      </button>
                    </div>
                  </div>
                ) : null}

                {/* Risk-First Position Size Calculator */}
                <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
                  {/* Inputs */}
                  <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:col-span-7">
                    <div>
                      <label className="block text-[11px] text-muted-foreground">
                        Total Capital (₹)
                      </label>
                      <input
                        type="number"
                        min={1000}
                        step={5000}
                        value={plan.totalCapital}
                        onChange={(e) =>
                          handlePlanFieldChange(stock, {
                            totalCapital: Math.max(0, Number(e.target.value) || 0),
                          })
                        }
                        className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] text-muted-foreground">
                        Max Risk % / Trade
                      </label>
                      <input
                        type="number"
                        min={0.1}
                        max={5}
                        step={0.25}
                        value={plan.maxRiskPct}
                        onChange={(e) =>
                          handlePlanFieldChange(stock, {
                            maxRiskPct: Math.max(0.1, Number(e.target.value) || 1),
                          })
                        }
                        className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] text-muted-foreground">
                        Planned Entry (₹)
                      </label>
                      <input
                        type="number"
                        min={0.05}
                        step={0.5}
                        value={plan.plannedEntry}
                        onChange={(e) =>
                          handlePlanFieldChange(stock, {
                            plannedEntry: Math.max(0.05, Number(e.target.value) || 0.05),
                          })
                        }
                        className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] text-muted-foreground">
                        Stop-Loss Price (₹)
                      </label>
                      <input
                        type="number"
                        min={0}
                        step={0.5}
                        value={plan.plannedStopLoss}
                        onChange={(e) =>
                          handlePlanFieldChange(stock, {
                            plannedStopLoss: Math.max(0, Number(e.target.value) || 0),
                          })
                        }
                        className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums"
                      />
                    </div>

                    <div className="col-span-1 sm:col-span-2">
                      <label className="block text-[11px] text-muted-foreground">
                        Side
                      </label>
                      <select
                        aria-label={`Trade side for ${stock.symbol}`}
                        value={plan.side ?? "LONG"}
                        onChange={(e) =>
                          handlePlanFieldChange(stock, {
                            side: e.target.value === "SHORT" ? "SHORT" : "LONG",
                          })
                        }
                        className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs"
                      >
                        <option value="LONG">LONG (buy first)</option>
                        <option value="SHORT">SHORT (sell first)</option>
                      </select>
                    </div>

                    <div className="col-span-1 sm:col-span-2">
                      <label className="block text-[11px] text-muted-foreground">
                        Target Price (₹, optional)
                      </label>
                      <input
                        type="number"
                        min={0}
                        step={plan.tickSize ?? 0.05}
                        value={plan.plannedTarget ?? ""}
                        placeholder="e.g. 2R target"
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          handlePlanFieldChange(stock, {
                            plannedTarget: Number.isFinite(v) && v > 0 ? v : 0,
                          });
                        }}
                        className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums"
                      />
                    </div>

                    <div className="col-span-1 sm:col-span-2">
                      <label className="block text-[11px] text-muted-foreground">
                        Product / Margin Mode
                      </label>
                      <select
                        value={plan.productMode ?? "MIS"}
                        onChange={(e) =>
                          handlePlanFieldChange(stock, {
                            productMode: e.target.value === "CNC" ? "CNC" : "MIS",
                          })
                        }
                        className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs"
                      >
                        <option value="MIS">MIS Intraday (5× Margin · 0.025% STT)</option>
                        <option value="CNC">CNC Delivery (1× Cash · 0.1% STT)</option>
                      </select>
                    </div>

                    <div className="col-span-2 sm:col-span-4">
                      <label className="block text-[11px] text-muted-foreground">
                        Key Price Levels &amp; Trigger Plan (Step 5)
                      </label>
                      <input
                        type="text"
                        value={plan.keyLevelsNote}
                        onChange={(e) =>
                          handlePlanFieldChange(stock, { keyLevelsNote: e.target.value })
                        }
                        placeholder="e.g. 15m ORB High, VWAP pullback support, invalidation level..."
                        className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs"
                      />
                    </div>
                  </div>

                  {/* Computed Risk-First Outputs */}
                  <div className="grid grid-cols-2 gap-2.5 lg:col-span-5">
                    <div className="rounded-md border border-border/70 bg-background/60 p-2.5">
                      <div className="text-[10px] text-muted-foreground">Max Planned Risk</div>
                      <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-danger">
                        {formatInr(plan.maxRiskAmount, 0)}
                      </div>
                      <div className="font-mono text-[10px] text-muted-foreground">
                        Risk/sh: {formatInr(plan.riskPerShare, 2)} · Tick ₹{(plan.tickSize ?? 0.05).toFixed(2)}
                      </div>
                    </div>

                    <div className="rounded-md border border-primary/40 bg-primary/5 p-2.5">
                      <div className="text-[10px] text-muted-foreground">Exact Position Size</div>
                      <div className="mt-0.5 font-mono text-sm font-bold tabular-nums text-primary">
                        {plan.calculatedQuantity.toLocaleString("en-IN")} shares
                      </div>
                      <div className="font-mono text-[10px] text-muted-foreground">
                        {plan.netRewardRatio != null
                          ? `Net R:R ${plan.netRewardRatio.toFixed(2)}R (after fees)`
                          : "floor(Risk / SL dist)"}
                      </div>
                    </div>

                    <div
                      className={cn(
                        "col-span-2 rounded-md border p-2.5 flex items-center justify-between gap-2",
                        plan.capitalAllocationPct >= 99.5
                          ? "border-warning/45 bg-warning/10"
                          : "border-border/70 bg-background/60",
                      )}
                    >
                      <div className="space-y-0.5">
                        <div className="text-[10px] text-muted-foreground">
                          {plan.productMode === "CNC" ? "CNC Cash Required (1×)" : "MIS Margin Required (5×)"} · Notional{" "}
                          {formatInr(plan.capitalDeployed, 0)}
                        </div>
                        <div className="font-mono text-xs font-semibold tabular-nums text-foreground">
                          {formatInr(plan.marginRequired ?? plan.capitalDeployed, 0)} ({plan.capitalAllocationPct.toFixed(1)}% of capital)
                        </div>
                        {typeof plan.estimatedCharges === "number" && (
                          <div className="font-mono text-[10px] text-muted-foreground">
                            NSE Charges (Brok/STT/GST/Stamp):{" "}
                            <strong className="text-foreground">{formatInr(plan.estimatedCharges, 2)}</strong>
                            {typeof plan.breakevenMovePct === "number"
                              ? ` · Breakeven ${plan.breakevenMovePct.toFixed(3)}%`
                              : ""}
                          </div>
                        )}
                        <div className="font-mono text-[10px] text-muted-foreground">
                          Fees at stop{" "}
                          <strong className="text-foreground">
                            {typeof plan.feesAtStop === "number" ? formatInr(plan.feesAtStop, 2) : "—"}
                          </strong>
                          {" · "}Fees at target{" "}
                          <strong className="text-foreground">
                            {typeof plan.feesAtTarget === "number" ? formatInr(plan.feesAtTarget, 2) : "—"}
                          </strong>
                          {" · "}Breakeven{" "}
                          <strong className="text-foreground">
                            {typeof plan.breakevenPrice === "number" ? formatInr(plan.breakevenPrice, 2) : "—"}
                          </strong>
                        </div>
                      </div>
                      {plan.capitalAllocationPct >= 99.5 && (
                        <span className="font-mono text-[10px] font-semibold text-warning">
                          High Single-Trade %
                        </span>
                      )}
                    </div>
                  </div>
                </div>

                {/* Live Dynamic Volatility Scaling Comparison */}
                {plan.riskPerShare > 0 && (
                  <div className="rounded-md border border-border/60 bg-background/50 px-3 py-2 text-[11px] text-muted-foreground flex flex-wrap items-center justify-between gap-2">
                    <span>
                      <strong className="text-foreground">Dynamic Volatility Scaling:</strong> Current{" "}
                      <span className="font-mono text-foreground">{formatInr(plan.riskPerShare, 2)}</span> SL →{" "}
                      <span className="font-mono font-semibold text-primary">
                        {plan.calculatedQuantity} shares
                      </span>{" "}
                      vs. 2× wider{" "}
                      <span className="font-mono text-foreground">{formatInr(doubleSlDistance, 2)}</span> SL →{" "}
                      <span className="font-mono font-semibold text-foreground">
                        {doubleSlQty} shares
                      </span>{" "}
                      (keeps rupee risk constant at {formatInr(plan.maxRiskAmount, 0)}).
                      {" "}No trailing-stop engine runs from this sizer - trail manually in your broker terminal.
                    </span>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}

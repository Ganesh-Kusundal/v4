import { useMemo, useState, type FormEvent } from "react";
import {
  AlertOctagon,
  BookOpenCheck,
  CheckCircle2,
  Lock,
  Plus,
  Trash2,
} from "lucide-react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  formatInr,
  formatSignedInr,
  getTodayIso,
  type CatalystType,
  type IntradayComputedPayload,
  type IntradayEdgeState,
  type JournalEntry,
} from "@/lib/intradayEdge";
import { cn } from "@/lib/utils";

interface ProcessJournalTabProps {
  state: IntradayEdgeState;
  computed: IntradayComputedPayload;
  onAddJournalEntry: (entry: Omit<JournalEntry, "id">) => void;
  onDeleteJournalEntry: (id: string) => void;
  onUnlockRevengeCooldown: () => void;
}

export function ProcessJournalTab({
  state,
  computed,
  onAddJournalEntry,
  onDeleteJournalEntry,
  onUnlockRevengeCooldown,
}: ProcessJournalTabProps) {
  const analytics = computed.journalAnalytics;

  const [date, setDate] = useState(getTodayIso());
  const [symbol, setSymbol] = useState(
    state.candidates.find((c) => c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE")
      ?.symbol ?? "SBIN",
  );
  const [sector, setSector] = useState("Banking");
  const [catalystType, setCatalystType] = useState<CatalystType>("Quarterly Results");
  const [selectionReason, setSelectionReason] = useState("");
  const [criteriaScore, setCriteriaScore] = useState("5/5");
  const [entry, setEntry] = useState("825");
  const [stopLoss, setStopLoss] = useState("817");
  const [result, setResult] = useState<JournalEntry["result"]>("Profit");
  const [pnl, setPnl] = useState("2000");
  const [processFollowed, setProcessFollowed] = useState<boolean>(true);
  const [notes, setNotes] = useState("");

  // Revenge-trading cooldown modal checklist
  const [checkResetEmotion, setCheckResetEmotion] = useState(false);
  const [checkRerunFilter, setCheckRerunFilter] = useState(false);
  const [checkRiskCap, setCheckRiskCap] = useState(false);

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (state.revengeCooldownActive) return;

    const isNoTrade = result === "No-Trade";
    const parsedPnl = isNoTrade
      ? 0
      : result === "Loss"
        ? -Math.abs(Number(pnl) || 0)
        : result === "Breakeven"
          ? 0
          : Math.abs(Number(pnl) || 0);

    onAddJournalEntry({
      date,
      symbol: isNoTrade ? "NO-TRADE" : symbol.trim().toUpperCase() || "STOCK",
      sector: isNoTrade ? "Cash" : sector.trim() || "Other",
      catalystType: isNoTrade ? "None" : catalystType,
      marketSentiment: state.tradingDay.macroContext.overallSentiment,
      selectionReason:
        selectionReason.trim() ||
        (isNoTrade ? "Stayed in cash — no 5/5 setup available" : "Passed 5-point selection filter"),
      criteriaScore: isNoTrade ? "0/5" : criteriaScore,
      entry: isNoTrade ? 0 : Number(entry) || 0,
      stopLoss: isNoTrade ? 0 : Number(stopLoss) || 0,
      result,
      pnl: parsedPnl,
      processFollowed,
      notes: notes.trim(),
    });

    setSelectionReason("");
    setNotes("");
    if (result === "Loss") {
      setCheckResetEmotion(false);
      setCheckRerunFilter(false);
      setCheckRiskCap(false);
    }
  };

  const chartData = [
    {
      name: "Process Followed",
      winRate: analytics.processComparison.followed.winRatePct,
      netPnl: analytics.processComparison.followed.netPnl,
      color: "hsl(var(--success))",
    },
    {
      name: "Process Skipped",
      winRate: analytics.processComparison.skipped.winRatePct,
      netPnl: analytics.processComparison.skipped.netPnl,
      color: "hsl(var(--danger))",
    },
  ];

  return (
    <div className="space-y-5">
      {/* Rule #5: Revenge-Trading Cooldown Modal / Gate */}
      {state.revengeCooldownActive && (
        <div
          role="dialog"
          aria-modal="false"
          aria-label="Pause and Reset — Avoid Revenge Trading"
          className="rounded-lg border-2 border-danger/60 bg-danger/10 p-5 space-y-3"
        >
          <div className="flex items-start gap-3">
            <AlertOctagon className="mt-0.5 h-5 w-5 shrink-0 text-danger" aria-hidden="true" />
            <div>
              <h2 className="text-sm font-semibold text-foreground">
                Rule #5 · Pause &amp; Reset — Avoid Revenge Trading
              </h2>
              <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">
                You logged a losing trade{state.lastLossSymbol ? ` on ${state.lastLossSymbol}` : ""}. Step back for 5 minutes and confirm your process reset before logging or taking the next trade.
              </p>
            </div>
          </div>

          <div className="space-y-2 rounded-md border border-border/60 bg-card p-3 text-xs">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={checkResetEmotion}
                onChange={(e) => setCheckResetEmotion(e.target.checked)}
              />
              <span>I accept the loss as planned risk and am not trying to &ldquo;win it back&rdquo; immediately.</span>
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={checkRerunFilter}
                onChange={(e) => setCheckRerunFilter(e.target.checked)}
              />
              <span>I will re-run the 5-Point Stock Selection Filter before selecting the next setup.</span>
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={checkRiskCap}
                onChange={(e) => setCheckRiskCap(e.target.checked)}
              />
              <span>My next trade strictly respects my fixed 1% max rupee risk and position sizing formula.</span>
            </label>
          </div>

          <div className="flex justify-end">
            <button
              type="button"
              disabled={!checkResetEmotion || !checkRerunFilter || !checkRiskCap}
              onClick={onUnlockRevengeCooldown}
              className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3.5 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-45"
            >
              <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Confirm Reset &amp; Unlock Journal</span>
            </button>
          </div>
        </div>
      )}

      {/* Discipline Analytics Row */}
      <section className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:col-span-7">
          <div className="rounded-lg border border-border/70 bg-card p-3.5">
            <div className="text-[11px] text-muted-foreground">Total Net P&amp;L</div>
            <div
              className={cn(
                "mt-1 font-mono text-lg font-semibold tabular-nums",
                analytics.totalNetPnl >= 0 ? "text-success" : "text-danger",
              )}
            >
              {formatSignedInr(analytics.totalNetPnl)}
            </div>
            <div className="mt-1 font-mono text-[11px] text-muted-foreground">
              {analytics.tradeCount} trades · {analytics.noTradeDays} cash days
            </div>
          </div>

          <div className="rounded-lg border border-success/35 bg-success/5 p-3.5">
            <div className="text-[11px] text-muted-foreground">Process Followed (Yes)</div>
            <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-success">
              {analytics.processComparison.followed.winRatePct.toFixed(0)}% WR
            </div>
            <div className="mt-1 font-mono text-[11px] text-muted-foreground">
              {formatSignedInr(analytics.processComparison.followed.netPnl)} ({analytics.processComparison.followed.trades}t)
            </div>
          </div>

          <div className="rounded-lg border border-danger/35 bg-danger/5 p-3.5">
            <div className="text-[11px] text-muted-foreground">Process Skipped (No)</div>
            <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-danger">
              {analytics.processComparison.skipped.winRatePct.toFixed(0)}% WR
            </div>
            <div className="mt-1 font-mono text-[11px] text-muted-foreground">
              {formatSignedInr(analytics.processComparison.skipped.netPnl)} ({analytics.processComparison.skipped.trades}t)
            </div>
          </div>

          <div className="rounded-lg border border-border/70 bg-card p-3.5">
            <div className="text-[11px] text-muted-foreground">Overall Win Rate</div>
            <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-foreground">
              {analytics.overallWinRatePct.toFixed(1)}%
            </div>
            <div className="mt-1 font-mono text-[11px] text-muted-foreground">
              {analytics.totalLogged} sessions logged
            </div>
          </div>

          {/* Expectancy tiles (spec 0006 AC-13) */}
          <div className="col-span-2 grid grid-cols-2 gap-3 sm:col-span-4 sm:grid-cols-4">
            <div className="rounded-lg border border-success/35 bg-success/5 p-3.5">
              <div className="text-[11px] text-muted-foreground">Avg Win</div>
              <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-success">
                {analytics.avgWin > 0 ? formatSignedInr(analytics.avgWin) : "—"}
              </div>
              <div className="mt-1 font-mono text-[11px] text-muted-foreground">per winning trade</div>
            </div>
            <div className="rounded-lg border border-danger/35 bg-danger/5 p-3.5">
              <div className="text-[11px] text-muted-foreground">Avg Loss</div>
              <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-danger">
                {analytics.avgLoss < 0 ? formatSignedInr(analytics.avgLoss) : "—"}
              </div>
              <div className="mt-1 font-mono text-[11px] text-muted-foreground">per losing trade</div>
            </div>
            <div className="rounded-lg border border-border/70 bg-card p-3.5">
              <div className="text-[11px] text-muted-foreground">Payoff Ratio</div>
              <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-foreground">
                {analytics.payoffRatio == null ? "—" : `${analytics.payoffRatio.toFixed(2)}x`}
              </div>
              <div className="mt-1 font-mono text-[11px] text-muted-foreground">avg win / avg loss</div>
            </div>
            <div className="rounded-lg border border-border/70 bg-card p-3.5">
              <div className="text-[11px] text-muted-foreground">Expectancy / Trade</div>
              <div
                className={cn(
                  "mt-1 font-mono text-lg font-semibold tabular-nums",
                  analytics.expectancyPerTrade >= 0 ? "text-success" : "text-danger",
                )}
              >
                {analytics.tradeCount > 0 ? formatSignedInr(analytics.expectancyPerTrade) : "—"}
              </div>
              <div className="mt-1 font-mono text-[11px] text-muted-foreground">expected value per trade</div>
            </div>
          </div>

          {/* Grouped Breakdown by Catalyst & Sentiment */}
          <div className="col-span-2 sm:col-span-4 rounded-lg border border-border/70 bg-card p-3.5">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div>
                <h3 className="text-xs font-semibold text-foreground">By Catalyst Type</h3>
                <div className="mt-2 space-y-1.5 text-xs">
                  {analytics.byCatalyst.length === 0 ? (
                    <p className="text-muted-foreground">No trades logged yet.</p>
                  ) : (
                    analytics.byCatalyst.map((row) => (
                      <div key={row.label} className="flex items-center justify-between font-mono text-[11px]">
                        <span className="font-sans text-muted-foreground">{row.label}</span>
                        <span>
                          {row.winRatePct.toFixed(0)}% ·{" "}
                          <strong className={row.netPnl >= 0 ? "text-success" : "text-danger"}>
                            {formatSignedInr(row.netPnl)}
                          </strong>
                        </span>
                      </div>
                    ))
                  )}
                </div>
              </div>
              <div>
                <h3 className="text-xs font-semibold text-foreground">By Market Sentiment</h3>
                <div className="mt-2 space-y-1.5 text-xs">
                  {analytics.bySentiment.length === 0 ? (
                    <p className="text-muted-foreground">No trades logged yet.</p>
                  ) : (
                    analytics.bySentiment.map((row) => (
                      <div key={row.label} className="flex items-center justify-between font-mono text-[11px]">
                        <span className="font-sans text-muted-foreground">{row.label}</span>
                        <span>
                          {row.winRatePct.toFixed(0)}% ·{" "}
                          <strong className={row.netPnl >= 0 ? "text-success" : "text-danger"}>
                            {formatSignedInr(row.netPnl)}
                          </strong>
                        </span>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </div>
          </div>
        </div>

        {/* Process Discipline Win Rate Chart */}
        <div className="rounded-lg border border-border/70 bg-card p-4 lg:col-span-5">
          <h3 className="text-xs font-semibold text-foreground">
            Win Rate: Process Followed vs. Skipped (%)
          </h3>
          <p className="mt-0.5 text-[11px] text-muted-foreground">
            Measures how stock-selection discipline directly impacts intraday outcomes
          </p>
          <div className="mt-3 h-[190px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData} margin={{ top: 8, right: 12, left: -16, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" opacity={0.5} />
                <XAxis
                  dataKey="name"
                  tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis
                  domain={[0, 100]}
                  tickFormatter={(v: number) => `${v}%`}
                  tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip
                  formatter={(value: unknown) => [`${Number(value ?? 0).toFixed(1)}%`, "Win Rate"]}
                  contentStyle={{
                    backgroundColor: "hsl(var(--card))",
                    borderColor: "hsl(var(--border))",
                    borderRadius: 8,
                    fontSize: 12,
                  }}
                />
                <Bar dataKey="winRate" radius={[4, 4, 0, 0]} maxBarSize={56}>
                  {chartData.map((entryItem) => (
                    <Cell key={entryItem.name} fill={entryItem.color} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
      </section>

      {/* Cumulative Equity Curve (spec 0006 AC-13) */}
      <section className="rounded-lg border border-border/70 bg-card p-4">
        <h3 className="text-xs font-semibold text-foreground">Cumulative Equity Curve (₹)</h3>
        <p className="mt-0.5 text-[11px] text-muted-foreground">
          Running net P&amp;L by trade date - trades only, cash days excluded.
        </p>
        {analytics.equityCurve.length === 0 ? (
          <p className="py-8 text-center text-xs text-muted-foreground">No trades logged yet.</p>
        ) : (
          <div className="mt-3 h-[220px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={analytics.equityCurve} margin={{ top: 8, right: 12, left: -8, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" opacity={0.5} />
                <XAxis
                  dataKey="date"
                  tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis
                  tickFormatter={(v: number) => formatInr(v, 0)}
                  tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
                  axisLine={false}
                  tickLine={false}
                  width={64}
                />
                <Tooltip
                  formatter={(value: unknown) => [formatSignedInr(Number(value ?? 0)), "Cumulative P&L"]}
                  labelFormatter={(label: unknown) => String(label ?? "")}
                  contentStyle={{
                    backgroundColor: "hsl(var(--card))",
                    borderColor: "hsl(var(--border))",
                    borderRadius: 8,
                    fontSize: 12,
                  }}
                />
                <ReferenceLine y={0} stroke="hsl(var(--border))" />
                <Area
                  type="monotone"
                  dataKey="cumulativePnl"
                  stroke="hsl(var(--primary))"
                  fill="hsl(var(--primary))"
                  fillOpacity={0.15}
                  strokeWidth={2}
                  dot={analytics.equityCurve.length === 1}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
      </section>

      {/* Log New Journal Entry Form */}
      <section className="rounded-lg border border-border/70 bg-card p-4">
        <div className="flex items-center justify-between gap-2 border-b border-border/60 pb-3">
          <div>
            <h2 className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
              <BookOpenCheck className="h-4 w-4 text-primary" aria-hidden="true" />
              <span>Log Trade or No-Trade Day</span>
            </h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Track P&amp;L alongside process discipline over multiple weeks to identify your highest-edge setups.
            </p>
          </div>
          {state.revengeCooldownActive && (
            <span className="inline-flex items-center gap-1 rounded border border-danger/40 bg-danger/10 px-2 py-0.5 font-mono text-[11px] text-danger">
              <Lock className="h-3 w-3" aria-hidden="true" />
              Cooldown Active
            </span>
          )}
        </div>

        <form onSubmit={handleSubmit} className="mt-3 space-y-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-6">
            <div>
              <label htmlFor="jrn-date" className="block text-[11px] text-muted-foreground">
                Date
              </label>
              <input
                id="jrn-date"
                type="date"
                required
                value={date}
                onChange={(e) => setDate(e.target.value)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-xs"
              />
            </div>

            <div>
              <label htmlFor="jrn-result" className="block text-[11px] text-muted-foreground">
                Outcome
              </label>
              <select
                id="jrn-result"
                value={result}
                onChange={(e) => setResult(e.target.value as JournalEntry["result"])}
                className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 text-xs"
              >
                <option value="Profit">Profit</option>
                <option value="Loss">Loss (Triggers Cooldown)</option>
                <option value="Breakeven">Breakeven</option>
                <option value="No-Trade">No-Trade Day (Cash)</option>
              </select>
            </div>

            <div>
              <label htmlFor="jrn-sym" className="block text-[11px] text-muted-foreground">
                Stock Symbol
              </label>
              <input
                id="jrn-sym"
                type="text"
                disabled={result === "No-Trade"}
                value={result === "No-Trade" ? "NO-TRADE" : symbol}
                onChange={(e) => setSymbol(e.target.value.toUpperCase())}
                className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs disabled:opacity-50"
              />
            </div>

            <div>
              <label htmlFor="jrn-cat" className="block text-[11px] text-muted-foreground">
                Catalyst Type
              </label>
              <select
                id="jrn-cat"
                disabled={result === "No-Trade"}
                value={catalystType}
                onChange={(e) => setCatalystType(e.target.value as CatalystType)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 text-xs disabled:opacity-50"
              >
                <option value="Quarterly Results">Quarterly Results</option>
                <option value="Sector News">Sector News</option>
                <option value="Global Cues">Global Cues</option>
                <option value="None">None</option>
              </select>
            </div>

            <div>
              <label htmlFor="jrn-score" className="block text-[11px] text-muted-foreground">
                5-Point Score
              </label>
              <select
                id="jrn-score"
                disabled={result === "No-Trade"}
                value={criteriaScore}
                onChange={(e) => setCriteriaScore(e.target.value)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-xs disabled:opacity-50"
              >
                <option value="5/5">5/5</option>
                <option value="4/5">4/5</option>
                <option value="3/5">3/5</option>
                <option value="2/5">2/5</option>
                <option value="1/5">1/5</option>
              </select>
            </div>

            <div>
              <label htmlFor="jrn-pnl" className="block text-[11px] text-muted-foreground">
                Net P&amp;L (₹)
              </label>
              <input
                id="jrn-pnl"
                type="number"
                step="50"
                disabled={result === "No-Trade" || result === "Breakeven"}
                value={result === "No-Trade" || result === "Breakeven" ? "0" : pnl}
                onChange={(e) => setPnl(e.target.value)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums disabled:opacity-50"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-12">
            <div className="sm:col-span-2">
              <label htmlFor="jrn-entry" className="block text-[11px] text-muted-foreground">
                Entry (₹)
              </label>
              <input
                id="jrn-entry"
                type="number"
                step="0.5"
                disabled={result === "No-Trade"}
                value={result === "No-Trade" ? "0" : entry}
                onChange={(e) => setEntry(e.target.value)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-xs tabular-nums disabled:opacity-50"
              />
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="jrn-sl" className="block text-[11px] text-muted-foreground">
                Stop-Loss (₹)
              </label>
              <input
                id="jrn-sl"
                type="number"
                step="0.5"
                disabled={result === "No-Trade"}
                value={result === "No-Trade" ? "0" : stopLoss}
                onChange={(e) => setStopLoss(e.target.value)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-xs tabular-nums disabled:opacity-50"
              />
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="jrn-sector" className="block text-[11px] text-muted-foreground">
                Sector
              </label>
              <input
                id="jrn-sector"
                type="text"
                disabled={result === "No-Trade"}
                value={result === "No-Trade" ? "Cash" : sector}
                onChange={(e) => setSector(e.target.value)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 text-xs disabled:opacity-50"
              />
            </div>

            <div className="sm:col-span-6">
              <label htmlFor="jrn-reason" className="block text-[11px] text-muted-foreground">
                Selection Reason &amp; Post-Trade Notes
              </label>
              <input
                id="jrn-reason"
                type="text"
                value={selectionReason}
                onChange={(e) => setSelectionReason(e.target.value)}
                placeholder="Why was this stock selected? Did volume & VWAP confirm?"
                className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs"
              />
            </div>
          </div>

          {/* Mandatory Process Followed Toggle */}
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-border/70 bg-background/60 px-3 py-2.5">
            <div className="flex flex-wrap items-center gap-3">
              <span className="text-xs font-medium text-foreground">
                Did I follow my stock selection process?
              </span>
              <div className="inline-flex rounded-md border border-border bg-card p-0.5">
                <button
                  type="button"
                  onClick={() => setProcessFollowed(true)}
                  aria-pressed={processFollowed}
                  className={cn(
                    "rounded px-3 py-1 text-xs font-medium transition-colors",
                    processFollowed
                      ? "bg-success text-white"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  Yes · Process Followed
                </button>
                <button
                  type="button"
                  onClick={() => setProcessFollowed(false)}
                  aria-pressed={!processFollowed}
                  className={cn(
                    "rounded px-3 py-1 text-xs font-medium transition-colors",
                    !processFollowed
                      ? "bg-danger text-white"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  No · Deviated
                </button>
              </div>
            </div>

            <button
              type="submit"
              disabled={state.revengeCooldownActive}
              className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3.5 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-45"
            >
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Save Journal Entry</span>
            </button>
          </div>
        </form>
      </section>

      {/* Journal Ledger Table */}
      <section className="rounded-lg border border-border/70 bg-card p-4">
        <h3 className="text-sm font-semibold text-foreground">Trade &amp; Process Ledger</h3>
        <div className="mt-3 overflow-x-auto">
          {state.journalEntries.length === 0 ? (
            <p className="py-8 text-center text-xs text-muted-foreground">
              No journal entries recorded yet.
            </p>
          ) : (
            <table className="w-full border-collapse text-xs">
              <thead>
                <tr className="border-b border-border/70 text-[11px] text-muted-foreground">
                  <th className="py-2 text-left font-medium">Date</th>
                  <th className="py-2 text-left font-medium">Stock</th>
                  <th className="py-2 text-left font-medium">Catalyst</th>
                  <th className="py-2 text-center font-medium">Score</th>
                  <th className="py-2 text-right font-medium">Entry / SL</th>
                  <th className="py-2 text-center font-medium">Process?</th>
                  <th className="py-2 text-right font-medium">Outcome / P&amp;L</th>
                  <th className="py-2 text-left font-medium pl-4">Selection Notes</th>
                  <th className="py-2 text-right font-medium" />
                </tr>
              </thead>
              <tbody className="divide-y divide-border/50">
                {state.journalEntries.map((item) => (
                  <tr key={item.id} className="hover:bg-muted/30">
                    <td className="py-2.5 pr-2 font-mono text-[11px] tabular-nums text-muted-foreground whitespace-nowrap">
                      {item.date}
                    </td>
                    <td className="py-2.5 pr-2 font-mono font-semibold text-foreground whitespace-nowrap">
                      {item.symbol}
                    </td>
                    <td className="py-2.5 pr-2 text-muted-foreground whitespace-nowrap">
                      {item.catalystType}
                    </td>
                    <td className="py-2.5 px-2 text-center font-mono tabular-nums">
                      {item.criteriaScore}
                    </td>
                    <td className="py-2.5 px-2 text-right font-mono text-[11px] tabular-nums whitespace-nowrap">
                      {item.result === "No-Trade"
                        ? "—"
                        : `${formatInr(item.entry, 0)} / ${formatInr(item.stopLoss, 0)}`}
                    </td>
                    <td className="py-2.5 px-2 text-center">
                      <span
                        className={cn(
                          "rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold",
                          item.processFollowed
                            ? "border-success/40 bg-success/10 text-success"
                            : "border-danger/40 bg-danger/10 text-danger",
                        )}
                      >
                        {item.processFollowed ? "YES" : "NO"}
                      </span>
                    </td>
                    <td className="py-2.5 px-2 text-right font-mono font-semibold tabular-nums whitespace-nowrap">
                      {item.result === "No-Trade" ? (
                        <span className="text-warning">No-Trade</span>
                      ) : (
                        <span className={item.pnl >= 0 ? "text-success" : "text-danger"}>
                          {formatSignedInr(item.pnl)}
                        </span>
                      )}
                    </td>
                    <td className="py-2.5 pl-4 text-muted-foreground max-w-xs truncate" title={item.selectionReason || item.notes}>
                      {item.selectionReason || item.notes || "—"}
                    </td>
                    <td className="py-2.5 pl-2 text-right">
                      <button
                        type="button"
                        onClick={() => onDeleteJournalEntry(item.id)}
                        aria-label={`Delete journal entry ${item.symbol}`}
                        className="text-muted-foreground hover:text-danger"
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </div>
  );
}

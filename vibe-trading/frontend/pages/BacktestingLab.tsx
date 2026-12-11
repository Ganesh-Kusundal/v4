import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { AlertCircle, Play, RotateCcw } from "lucide-react";
import { api, type RunData } from "@/lib/api";
import { getStreamClient } from "@/lib/stream";
import { EquityChart } from "@/components/charts/EquityChart";
import { cn } from "@/lib/utils";

const STRATEGIES = [
  { id: "sma_cross", label: "SMA Crossover" },
  { id: "mean_reversion", label: "Mean Reversion" },
  { id: "bracket_breakout", label: "Bracket Breakout" },
] as const;

/**
 * Backtesting lab over the 202 + run-id contract (W4E T7): submit a
 * PlanSpec, show the run id/mode/fill model immediately, poll the server
 * run record, and render server metrics/equity/trades only. The replay
 * controls send W3D clock commands over the one stream connection.
 */
export function BacktestingLab() {
  const [symbol, setSymbol] = useState("RELIANCE");
  const [strategy, setStrategy] = useState<string>("sma_cross");
  const [capital, setCapital] = useState("100000");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const [mode, setMode] = useState<string | null>(null);
  const [fillModel, setFillModel] = useState<string | null>(null);
  const [run, setRun] = useState<RunData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [replayStatus, setReplayStatus] = useState<string>("idle");
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const stopPolling = useCallback(() => {
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = null;
  }, []);

  useEffect(() => stopPolling, [stopPolling]);

  useEffect(() => {
    const client = getStreamClient();
    const off = client.on((envelope) => {
      if (envelope.type.startsWith("replay-") || envelope.type === "replay_stopped") {
        setReplayStatus(envelope.type);
      }
    });
    return off;
  }, []);

  const pollRun = useCallback(
    async (id: string) => {
      try {
        const next = await api.getRun(id);
        setRun(next);
        if (next.status === "completed" || next.status === "failed") stopPolling();
      } catch {
        stopPolling();
      }
    },
    [stopPolling],
  );

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    setRun(null);
    stopPolling();
    const epochDay = (iso: string) => (iso ? Math.floor(Date.parse(iso) / 1000) : undefined);
    try {
      const submitted = await api.submitRun({
        universe: [symbol.trim().toUpperCase() || "RELIANCE"],
        strategy: { id: strategy },
        interval: "D",
        from: epochDay(fromDate),
        to: epochDay(toDate),
        initial_capital: Number(capital) || 100_000,
        fill_model: "simulated",
        window_days: 252,
        sizing: {},
      });
      setRunId(submitted.run_id);
      setMode(submitted.mode);
      setFillModel(submitted.fill_model);
      await pollRun(submitted.run_id);
      pollRef.current = setInterval(() => void pollRun(submitted.run_id), 1000);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Run submission failed");
    } finally {
      setSubmitting(false);
    }
  };

  const metrics = (run?.metrics ?? {}) as Record<string, unknown>;
  const metricValue = (key: string) => {
    const v = metrics[key];
    return typeof v === "number" && Number.isFinite(v) ? v.toFixed(4) : "—";
  };
  const trades = run?.trade_markers ?? [];
  const client = () => getStreamClient();
  const replayInstrument = `NSE:${symbol.trim().toUpperCase() || "RELIANCE"}`;

  return (
    <div className="mx-auto max-w-5xl space-y-5 p-4 sm:p-6">
      <header className="border-b pb-4">
        <h1 className="text-2xl font-semibold">Backtesting Lab</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Submissions answer 202 with a run id; results are read back from the server run record.
        </p>
      </header>

      <form onSubmit={(e) => void onSubmit(e)} className="rounded-xl border bg-card p-5 shadow-sm">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <label className="grid gap-1 text-sm">
            <span>Symbol</span>
            <input value={symbol} onChange={(e) => setSymbol(e.target.value)} className="rounded-md border bg-background px-3 py-2" />
          </label>
          <label className="grid gap-1 text-sm">
            <span>Strategy</span>
            <select value={strategy} onChange={(e) => setStrategy(e.target.value)} className="rounded-md border bg-background px-3 py-2">
              {STRATEGIES.map((s) => (
                <option key={s.id} value={s.id}>{s.label}</option>
              ))}
            </select>
          </label>
          <label className="grid gap-1 text-sm">
            <span>Initial capital</span>
            <input value={capital} onChange={(e) => setCapital(e.target.value)} inputMode="decimal" className="rounded-md border bg-background px-3 py-2" />
          </label>
          <label className="grid gap-1 text-sm">
            <span>From</span>
            <input type="date" value={fromDate} onChange={(e) => setFromDate(e.target.value)} className="rounded-md border bg-background px-3 py-2" />
          </label>
          <label className="grid gap-1 text-sm">
            <span>To</span>
            <input type="date" value={toDate} onChange={(e) => setToDate(e.target.value)} className="rounded-md border bg-background px-3 py-2" />
          </label>
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <button type="submit" disabled={submitting} className="inline-flex items-center gap-1.5 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
            <Play className="h-4 w-4" /> {submitting ? "Submitting…" : "Run backtest"}
          </button>
          <button
            type="button"
            onClick={() => { stopPolling(); setRun(null); setRunId(null); setError(null); }}
            className="inline-flex items-center gap-1.5 rounded-md border px-3 py-2 text-sm"
          >
            <RotateCcw className="h-4 w-4" /> Reset
          </button>
          {runId ? <span className="text-xs text-muted-foreground">run {runId} · {mode} · fill model {fillModel}</span> : null}
        </div>
      </form>

      {error ? (
        <div role="alert" className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger">
          <AlertCircle className="mt-0.5 h-4 w-4" /> {error}
        </div>
      ) : null}

      {run ? (
        <section className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {[
              ["Total return", metricValue("total_return")],
              ["Sharpe", metricValue("sharpe")],
              ["Max drawdown", metricValue("max_drawdown")],
              ["Trades", metricValue("num_trades")],
              ["Rejected", metricValue("num_rejected")],
              ["Fees", metricValue("total_fees")],
            ].map(([label, value]) => (
              <div key={label} className="rounded-xl border bg-card p-4">
                <p className="text-xs text-muted-foreground">{label}</p>
                <p className="mt-1 font-mono text-lg tabular-nums">{value}</p>
              </div>
            ))}
          </div>
          <p className="text-sm text-muted-foreground">
            Status {run.status} · mode {run.mode ?? mode} · fill model {run.fill_model ?? fillModel}
            {run.error?.message ? ` · ${run.error.message}` : ""}
          </p>
          {run.equity_curve && run.equity_curve.length > 1 ? (
            <div className="rounded-xl border bg-card p-4">
              <EquityChart data={run.equity_curve} height={300} />
            </div>
          ) : null}
          {trades.length ? (
            <div className="overflow-x-auto rounded-xl border bg-card">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b text-left text-xs uppercase text-muted-foreground">
                    <th className="px-3 py-2">Time</th><th className="px-3 py-2">Side</th><th className="px-3 py-2">Price</th><th className="px-3 py-2">Qty</th><th className="px-3 py-2">Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {trades.map((t, i) => (
                    <tr key={i} className="border-b last:border-0">
                      <td className="px-3 py-2 font-mono text-xs">{t.time}</td>
                      <td className={cn("px-3 py-2", t.side === "SELL" ? "text-danger" : "text-success")}>{t.side}</td>
                      <td className="px-3 py-2 font-mono tabular-nums">{t.price}</td>
                      <td className="px-3 py-2 font-mono tabular-nums">{t.qty ?? "—"}</td>
                      <td className="px-3 py-2">{t.reason ?? ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </section>
      ) : null}

      <section className="rounded-xl border bg-card p-5 shadow-sm" aria-label="Replay controls">
        <h2 className="font-semibold">Replay clock</h2>
        <p className="mt-1 text-sm text-muted-foreground">
          Clock commands go over the stream connection for {replayInstrument}; stop is terminal and
          answers with a sequenced replay-stopped frame. Last replay event: {replayStatus}
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <button type="button" className="rounded-md bg-primary px-3 py-1.5 text-sm text-primary-foreground" onClick={() => client().replayStart({ instrument: replayInstrument, interval: "5m" })}>Start replay</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm" onClick={() => client().replayPause()}>Pause</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm" onClick={() => client().replayResume()}>Resume</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm" onClick={() => client().replayStep()}>Step</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm" onClick={() => client().replaySpeed(2)}>Speed 2x</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm text-danger" onClick={() => client().replayStop()}>Stop replay</button>
        </div>
      </section>
    </div>
  );
}

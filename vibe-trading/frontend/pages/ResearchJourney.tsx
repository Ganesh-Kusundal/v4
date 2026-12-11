import { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, ArrowRight, CheckCircle2 } from "lucide-react";
import { api, type RunData } from "@/lib/api";
import { cn } from "@/lib/utils";

type Stage = "screen" | "backtest" | "window" | "result";

const STAGES: Array<{ id: Stage; label: string }> = [
  { id: "screen", label: "Screen" },
  { id: "backtest", label: "Backtest" },
  { id: "window", label: "Second window" },
  { id: "result", label: "Result" },
];

interface ScreenRow {
  symbol: string;
  score?: unknown;
  rank?: unknown;
}

/**
 * Research journey (W4E T8): build a PlanSpec stage by stage — screen,
 * backtest, a second (walk-forward) window, then the result. Every value
 * shown is a server value from the run record; the response states whether
 * the path was `screened` or `backtested` and the plan's fill model.
 */
export function ResearchJourney() {
  const [stage, setStage] = useState<Stage>("screen");
  const [scannerId, setScannerId] = useState("");
  const [universeText, setUniverseText] = useState("RELIANCE,TCS,INFY,HDFCBANK");
  const [asOf, setAsOf] = useState("");
  const [windowDays, setWindowDays] = useState("30");
  const [strategy, setStrategy] = useState("sma_cross");
  const [fillModel, setFillModel] = useState("simulated");
  const [capital, setCapital] = useState("100000");
  const [screenRun, setScreenRun] = useState<RunData | null>(null);
  const [backtestRun, setBacktestRun] = useState<RunData | null>(null);
  const [windowRun, setWindowRun] = useState<RunData | null>(null);
  const [pickedSymbol, setPickedSymbol] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const stopPolling = useCallback(() => {
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = null;
  }, []);

  useEffect(() => stopPolling, [stopPolling]);

  const universe = universeText.split(/[,\s]+/).map((s) => s.trim().toUpperCase()).filter(Boolean);

  const submitAndPoll = useCallback(
    async (
      body: Parameters<typeof api.submitRun>[0],
      apply: (run: RunData) => void,
    ) => {
      stopPolling();
      const submitted = await api.submitRun(body);
      const poll = async () => {
        const next = await api.getRun(submitted.run_id);
        apply(next);
        if (next.status === "completed" || next.status === "failed") stopPolling();
      };
      await poll();
      pollRef.current = setInterval(() => void poll().catch(() => stopPolling()), 1000);
      return submitted;
    },
    [stopPolling],
  );

  const runStage = async (nextStage: Stage) => {
    setBusy(true);
    setError(null);
    try {
      if (nextStage === "backtest" || nextStage === "screen") {
        // Screen stage submits a screened plan (scanner id when given).
        if (nextStage === "screen") {
          await submitAndPoll(
            {
              universe,
              strategy: { id: strategy },
              interval: "D",
              scan: scannerId.trim() ? { id: scannerId.trim() } : undefined,
              screen: scannerId.trim() ? undefined : { id: "manual-universe", version: "1" },
              as_of: asOf || undefined,
              window_days: Number(windowDays) || 30,
              fill_model: fillModel,
              sizing: {},
            },
            setScreenRun,
          );
        } else {
          const symbol = pickedSymbol ?? universe[0] ?? "RELIANCE";
          await submitAndPoll(
            {
              universe: [symbol],
              strategy: { id: strategy },
              interval: "D",
              initial_capital: Number(capital) || 100_000,
              fill_model: fillModel,
              window_days: Number(windowDays) || 30,
              sizing: {},
            },
            setBacktestRun,
          );
        }
      } else if (nextStage === "window") {
        const symbol = pickedSymbol ?? universe[0] ?? "RELIANCE";
        await submitAndPoll(
          {
            universe: [symbol],
            strategy: { id: strategy },
            interval: "D",
            initial_capital: Number(capital) || 100_000,
            fill_model: fillModel,
            window_days: Number(windowDays) || 30,
            sizing: { window_2: true },
          },
          setWindowRun,
        );
      }
      setStage(nextStage === "window" ? "result" : nextStage);
      if (nextStage === "backtest") setStage("window");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Stage failed");
    } finally {
      setBusy(false);
    }
  };

  const screenRows: ScreenRow[] = (() => {
    const result = screenRun?.result as Record<string, unknown> | null | undefined;
    const rows = result?.results;
    if (!Array.isArray(rows)) return [];
    return rows.map((r) => {
      const row = r as Record<string, unknown>;
      return { symbol: String(row.symbol ?? ""), score: row.score, rank: row.rank };
    }).filter((r) => r.symbol);
  })();

  const metric = (run: RunData | null, key: string) => {
    const v = (run?.metrics as Record<string, unknown> | undefined)?.[key];
    return typeof v === "number" && Number.isFinite(v) ? v.toFixed(4) : "—";
  };

  return (
    <div className="mx-auto max-w-5xl space-y-5 p-4 sm:p-6">
      <header className="border-b pb-4">
        <h1 className="text-2xl font-semibold">Research journey</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Screen, backtest, then a second window — each stage is a server run; results state their
          path (screened or backtested) and fill model.
        </p>
      </header>

      <ol className="flex flex-wrap gap-2" aria-label="Journey stages">
        {STAGES.map((s, i) => (
          <li
            key={s.id}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-sm",
              stage === s.id ? "border-primary bg-primary/10 font-medium" : "text-muted-foreground",
            )}
            aria-current={stage === s.id ? "step" : undefined}
          >
            <CheckCircle2 className={cn("h-3.5 w-3.5", stage === s.id ? "text-primary" : "opacity-40")} />
            {i + 1}. {s.label}
          </li>
        ))}
      </ol>

      {error ? (
        <div role="alert" className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger">
          <AlertCircle className="mt-0.5 h-4 w-4" /> {error}
        </div>
      ) : null}

      {stage === "screen" ? (
        <section className="rounded-xl border bg-card p-5 shadow-sm">
          <h2 className="font-semibold">1 · Screen</h2>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <label className="grid gap-1 text-sm">
              <span>Universe (comma-separated)</span>
              <input value={universeText} onChange={(e) => setUniverseText(e.target.value)} className="rounded-md border bg-background px-3 py-2" />
            </label>
            <label className="grid gap-1 text-sm">
              <span>Scanner id (optional)</span>
              <input value={scannerId} onChange={(e) => setScannerId(e.target.value)} placeholder="registered scanner id" className="rounded-md border bg-background px-3 py-2" />
            </label>
            <label className="grid gap-1 text-sm">
              <span>As of (ISO, required for screened runs)</span>
              <input value={asOf} onChange={(e) => setAsOf(e.target.value)} className="rounded-md border bg-background px-3 py-2" />
            </label>
            <label className="grid gap-1 text-sm">
              <span>Window days</span>
              <input value={windowDays} onChange={(e) => setWindowDays(e.target.value)} inputMode="numeric" className="rounded-md border bg-background px-3 py-2" />
            </label>
          </div>
          <button type="button" disabled={busy} onClick={() => void runStage("screen")} className="mt-4 inline-flex items-center gap-1.5 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
            Run screen <ArrowRight className="h-4 w-4" />
          </button>
          {screenRun ? (
            <div className="mt-4">
              <p className="text-sm text-muted-foreground">
                run {screenRun.run_id} · {screenRun.mode} · fill model {screenRun.fill_model} · {screenRun.status}
              </p>
              {screenRows.length ? (
                <ul className="mt-2 divide-y rounded-lg border">
                  {screenRows.map((row) => (
                    <li key={row.symbol} className="flex items-center justify-between px-3 py-2 text-sm">
                      <span className="font-mono">{row.symbol}</span>
                      <span className="text-muted-foreground">score {String(row.score ?? "—")} · rank {String(row.rank ?? "—")}</span>
                      <button type="button" className="rounded border px-2 py-0.5 text-xs" onClick={() => setPickedSymbol(row.symbol)}>
                        Pick for backtest
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-2 text-sm text-muted-foreground">No screened rows returned yet.</p>
              )}
              <button type="button" disabled={busy} onClick={() => setStage("backtest")} className="mt-3 inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm disabled:opacity-50">
                Continue to backtest <ArrowRight className="h-4 w-4" />
              </button>
            </div>
          ) : null}
        </section>
      ) : null}

      {stage === "backtest" || stage === "window" ? (
        <section className="rounded-xl border bg-card p-5 shadow-sm">
          <h2 className="font-semibold">{stage === "backtest" ? "2 · Backtest" : "3 · Second window"}</h2>
          <p className="mt-1 text-sm text-muted-foreground">
            {stage === "backtest"
              ? `Backtesting ${pickedSymbol ?? universe[0] ?? "RELIANCE"} — the window stage re-runs the same plan over a second window so the two server results can be compared.`
              : "Second-window run submitted below; both windows are shown on the result stage."}
          </p>
          <div className="mt-3 grid gap-3 sm:grid-cols-3">
            <label className="grid gap-1 text-sm">
              <span>Strategy</span>
              <select value={strategy} onChange={(e) => setStrategy(e.target.value)} className="rounded-md border bg-background px-3 py-2">
                <option value="sma_cross">SMA Crossover</option>
                <option value="mean_reversion">Mean Reversion</option>
                <option value="bracket_breakout">Bracket Breakout</option>
              </select>
            </label>
            <label className="grid gap-1 text-sm">
              <span>Fill model</span>
              <input value={fillModel} onChange={(e) => setFillModel(e.target.value)} className="rounded-md border bg-background px-3 py-2" />
            </label>
            <label className="grid gap-1 text-sm">
              <span>Initial capital</span>
              <input value={capital} onChange={(e) => setCapital(e.target.value)} inputMode="decimal" className="rounded-md border bg-background px-3 py-2" />
            </label>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => void runStage(stage === "backtest" ? "backtest" : "window")}
            className="mt-4 inline-flex items-center gap-1.5 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50"
          >
            {stage === "backtest" ? "Run backtest" : "Run second window"} <ArrowRight className="h-4 w-4" />
          </button>
          {stage === "backtest" && backtestRun ? (
            <p className="mt-3 text-sm text-muted-foreground">
              run {backtestRun.run_id} · {backtestRun.mode} · fill model {backtestRun.fill_model} · total return {metric(backtestRun, "total_return")} · sharpe {metric(backtestRun, "sharpe")}
            </p>
          ) : null}
        </section>
      ) : null}

      {stage === "result" ? (
        <section className="rounded-xl border bg-card p-5 shadow-sm">
          <h2 className="font-semibold">4 · Result</h2>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            {[
              ["Screened", screenRun],
              ["Backtest window 1", backtestRun],
              ["Backtest window 2", windowRun],
            ].map(([label, run]) => {
              const r = run as RunData | null;
              return (
                <div key={label as string} className="rounded-lg border p-3 text-sm">
                  <p className="font-medium">{label as string}</p>
                  {r ? (
                    <dl className="mt-1 space-y-1 text-muted-foreground">
                      <div>run {r.run_id}</div>
                      <div>path {r.mode} · fill model {r.fill_model} · status {r.status}</div>
                      <div>total return {metric(r, "total_return")} · sharpe {metric(r, "sharpe")} · max drawdown {metric(r, "max_drawdown")}</div>
                    </dl>
                  ) : (
                    <p className="mt-1 text-muted-foreground">not run</p>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      ) : null}
    </div>
  );
}

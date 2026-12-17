import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle } from "lucide-react";
import { api, type PriceBar, type RunData } from "@/lib/api";
import type { BrainCycle, BrainRun, BrainRunSummary, TriedEntry } from "@/lib/brain";
import { BrainHeader } from "@/components/brain/BrainHeader";
import { DataPanel } from "@/components/brain/DataPanel";
import { DecisionGraph } from "@/components/brain/DecisionGraph";
import { ReviewPanel } from "@/components/brain/ReviewPanel";
import { RuleDiffView } from "@/components/brain/RuleDiffView";
import { ReplayPanel } from "@/components/backtest/ReplayPanel";
import { cn } from "@/lib/utils";

const START_COMMAND = "tradex-brain run --strategy sma_cross --symbols RELIANCE,TCS,INFY --from 2024-01-01 --to 2026-12-17";
const TABS = ["graph", "replay", "diff"] as const;
type Tab = (typeof TABS)[number];
const NO_INDICATORS = {};
const NO_LEVELS: never[] = [];

const errorText = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);
/** An IST date as UTC epoch seconds: the start of that day, or its last second. */
const istEpoch = (day: string, endOfDay: boolean) => Date.parse(`${day}T${endOfDay ? "23:59:59" : "00:00:00"}+05:30`) / 1000;

function Alert({ message }: { message: string }) {
  return (
    <div role="alert" className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger">
      <AlertCircle className="mt-0.5 h-4 w-4" aria-hidden="true" /> {message}
    </div>
  );
}

/** Brain Lab: reads the strategy brain's ledger (runs, slices, versions, proposals); computes nothing. */
export function BrainLab() {
  const { t } = useTranslation();
  const [runs, setRuns] = useState<BrainRunSummary[] | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [data, setData] = useState<{ run: BrainRun; cycles: BrainCycle[]; tried: TriedEntry[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [compare, setCompare] = useState<number | null>(null);
  const [cycleIndex, setCycleIndex] = useState<number | null>(null);
  const [tab, setTab] = useState<Tab>("graph");
  const [symbol, setSymbol] = useState("");
  const [bars, setBars] = useState<{ key: string; bars: PriceBar[] } | null>(null);
  const [barsError, setBarsError] = useState<string | null>(null);
  const [selectedDay, setSelectedDay] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api.getBrainRuns()
      .then((res) => {
        if (!live) return;
        setRuns(res.runs);
        setRunId(res.runs[0]?.run_id ?? null);
      })
      .catch((err) => live && setError(errorText(err, t("brainLab.errors.requestFailed"))));
    return () => { live = false; };
  }, [t]);

  useEffect(() => {
    if (!runId) return;
    let live = true;
    setData(null);
    setError(null);
    Promise.all([api.getBrainRun(runId), api.getBrainCycles(runId), api.getBrainTried(runId)])
      .then(([run, cycles, tried]) => {
        if (!live) return;
        const versions = run.versions.map((v) => v.version);
        setData({ run, cycles: cycles.cycles, tried: tried.tried });
        setVersion(versions.at(-1) ?? 0);
        setCompare(versions.at(-2) ?? null);
        setCycleIndex(cycles.cycles.at(-1)?.index ?? null);
        setSymbol(run.config.symbols[0] ?? "");
      })
      .catch((err) => live && setError(errorText(err, t("brainLab.errors.requestFailed"))));
    return () => { live = false; };
  }, [runId, t]);

  const cycle = data?.cycles.find((c) => c.index === cycleIndex) ?? null;
  const ruleSet = (v: number | null) => data?.run.versions.find((x) => x.version === v)?.rule_set ?? null;
  const barsKey = data && cycle && symbol ? `${data.run.run_id}|${symbol}|${cycle.index}` : null;

  // The replay reads the lake's bars for one symbol of the run over the open slice's window.
  useEffect(() => {
    if (tab !== "replay" || !data || !cycle || !symbol || !barsKey) return;
    const ctrl = new AbortController();
    setBarsError(null);
    setSelectedDay(null);
    api.getChartHistory(`NSE:${symbol}`, {
      interval: data.run.config.timeframe,
      from: istEpoch(cycle.window.start, false),
      to: istEpoch(cycle.window.end, true),
    }, ctrl.signal)
      .then((res) => setBars({ key: barsKey, bars: res.bars.map((b) => ({ ...b, time: String(b.time) })) }))
      .catch((err) => { if (!ctrl.signal.aborted) setBarsError(errorText(err, t("brainLab.errors.requestFailed"))); });
    return () => ctrl.abort();
  }, [tab, data, cycle, symbol, barsKey, t]);

  // The ledger stores no fills, so the replay run carries none: the panel plays bars only.
  const replayRun = useMemo<RunData | null>(() => (data ? { run_id: data.run.run_id, status: "completed" } : null), [data]);

  const header = (
    <header className="border-b pb-4">
      <h1 className="text-2xl font-semibold">{t("brainLab.title")}</h1>
      <p className="mt-1 text-sm text-muted-foreground">{t("brainLab.subtitle")}</p>
    </header>
  );

  if (error) return <div className="mx-auto max-w-[1600px] space-y-5 p-4 sm:p-6">{header}<Alert message={error} /></div>;

  if (runs && runs.length === 0) {
    return (
      <div className="mx-auto max-w-[1600px] space-y-5 p-4 sm:p-6">
        {header}
        <section className="space-y-2 rounded-xl border bg-card p-5 text-sm shadow-sm">
          <h2 className="font-medium">{t("brainLab.empty.title")}</h2>
          <p>{t("brainLab.empty.body")}</p>
          <pre className="overflow-x-auto rounded-md border bg-muted/30 p-3 text-xs"><code>{START_COMMAND}</code></pre>
          <p className="text-muted-foreground">{t("brainLab.empty.slow")}</p>
        </section>
      </div>
    );
  }

  if (!runs || !data) {
    return <div className="mx-auto max-w-[1600px] space-y-5 p-4 sm:p-6">{header}<p className="text-sm text-muted-foreground">{t("brainLab.loading")}</p></div>;
  }

  const { run, cycles, tried } = data;
  const current = ruleSet(version);
  const replayBars = bars?.key === barsKey ? bars.bars : null;
  // Picking the compared version as the open one leaves nothing to compare.
  const against = compare === version ? null : compare;
  const panels: Record<Tab, () => ReactNode> = {
    graph: () => (current ? <DecisionGraph ruleSet={current} rows={cycle?.rows ?? []} /> : null),
    diff: () => (current ? <RuleDiffView before={ruleSet(against)} after={current} /> : null),
    replay: () => (
      <div className="space-y-2 p-4">
        <label className="inline-grid gap-1 text-sm">
          <span>{t("brainLab.replay.symbol")}</span>
          <select value={symbol} onChange={(e) => setSymbol(e.target.value)} className="rounded-md border bg-background px-3 py-2">
            {run.config.symbols.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <p className="text-xs text-muted-foreground">{t("brainLab.replay.note")}</p>
        {barsError ? <p role="alert" className="text-sm text-danger">{t("brainLab.replay.failed", { message: barsError })}</p> : null}
        {!cycle ? <p className="text-sm text-muted-foreground">{t("brainLab.noSlices")}</p>
          : !replayBars ? (barsError ? null : <p className="text-sm text-muted-foreground">{t("brainLab.loading")}</p>)
          : replayBars.length === 0 ? <p className="text-sm text-muted-foreground">{t("brainLab.replay.noBars")}</p>
          : (
            <ReplayPanel
              key={barsKey}
              run={replayRun!}
              bars={replayBars}
              indicatorSeries={NO_INDICATORS}
              selectedDay={selectedDay}
              onSelectDay={setSelectedDay}
              instrument={`NSE:${symbol}`}
              interval={run.config.timeframe}
              levels={NO_LEVELS}
            />
          )}
      </div>
    ),
  };

  return (
    <div className="mx-auto max-w-[1600px] space-y-5 p-4 sm:p-6">
      {header}
      <BrainHeader
        runs={runs}
        run={run}
        onRun={setRunId}
        version={version}
        onVersion={setVersion}
        compare={against}
        onCompare={setCompare}
        cycles={cycles}
        cycleIndex={cycleIndex}
        onCycle={(index) => {
          setCycleIndex(index);
          // The graph shows the rules that were in force for the slice it measures.
          const inForce = cycles.find((c) => c.index === index)?.version;
          if (inForce != null) setVersion(inForce);
        }}
      />
      <div className="grid gap-4 lg:grid-cols-[minmax(0,240px)_minmax(0,1fr)_minmax(0,340px)]">
        <DataPanel run={run} tried={tried} />
        <div className="min-w-0 rounded-xl border bg-card shadow-sm">
          <div role="tablist" className="flex flex-wrap items-center gap-1 border-b p-2">
            {TABS.map((id) => (
              <button
                key={id}
                id={`brain-tab-${id}`}
                type="button"
                role="tab"
                aria-selected={tab === id}
                aria-controls="brain-tabpanel"
                onClick={() => setTab(id)}
                className={cn(
                  "rounded-md px-3 py-1.5 text-sm transition-colors",
                  tab === id ? "bg-primary/10 font-medium text-primary" : "text-muted-foreground hover:bg-muted/60",
                )}
              >
                {t(`brainLab.tabs.${id}`)}
              </button>
            ))}
          </div>
          <div id="brain-tabpanel" role="tabpanel" aria-labelledby={`brain-tab-${tab}`}>
            {panels[tab]()}
          </div>
        </div>
        <ReviewPanel cycle={cycle} />
      </div>
    </div>
  );
}

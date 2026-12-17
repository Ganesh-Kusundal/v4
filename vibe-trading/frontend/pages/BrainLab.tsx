import { useCallback, useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle } from "lucide-react";
import { api } from "@/lib/api";
import { isStopped, type BrainCycle, type BrainRun, type BrainRunSummary, type TriedEntry } from "@/lib/brain";
import { BrainHeader, RunPicker } from "@/components/brain/BrainHeader";
import { BrainReplay } from "@/components/brain/BrainReplay";
import { DataPanel } from "@/components/brain/DataPanel";
import { DecisionGraph } from "@/components/brain/DecisionGraph";
import { ReviewPanel } from "@/components/brain/ReviewPanel";
import { RuleDiffView } from "@/components/brain/RuleDiffView";
import { cn } from "@/lib/utils";

const START_COMMAND = "tradex-brain run --strategy sma_cross --symbols RELIANCE,TCS,INFY --from 2024-01-01 --to 2026-12-17";
const TABS = ["graph", "replay", "diff"] as const;
type Tab = (typeof TABS)[number];
type Loaded = { run: BrainRun; cycles: BrainCycle[]; tried: TriedEntry[] };

const errorText = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);

function Alert({ message, onRetry }: { message: string; onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <div role="alert" className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger">
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      <span className="flex-1">{message}</span>
      <button type="button" onClick={onRetry} className="rounded-md border border-danger/40 px-3 py-1 text-sm">{t("brainLab.retry")}</button>
    </div>
  );
}

/** Brain Lab: reads the strategy brain's ledger (runs, slices, versions, proposals); computes nothing. */
export function BrainLab() {
  const { t } = useTranslation();
  const [runs, setRuns] = useState<BrainRunSummary[] | null>(null);
  const [runsError, setRunsError] = useState<string | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [version, setVersion] = useState(0);
  const [compare, setCompare] = useState<number | null>(null);
  const [cycleIndex, setCycleIndex] = useState<number | null>(null);
  const [tab, setTab] = useState<Tab>("graph");

  /** Refetch the run list and the open run (Refresh, Retry, and later the actions). No polling. */
  const refresh = useCallback(() => setReload((n) => n + 1), []);

  useEffect(() => {
    let live = true;
    setRunsError(null);
    api.getBrainRuns()
      .then((res) => {
        if (!live) return;
        setRuns(res.runs);
        setRunId((id) => (id && res.runs.some((r) => r.run_id === id) ? id : res.runs[0]?.run_id ?? null));
      })
      .catch((err) => live && setRunsError(errorText(err, t("brainLab.errors.requestFailed"))));
    return () => { live = false; };
  }, [reload, t]);

  useEffect(() => {
    if (!runId) return;
    let live = true;
    setRunError(null);
    Promise.all([api.getBrainRun(runId), api.getBrainCycles(runId), api.getBrainTried(runId)])
      .then(([run, cycles, tried]) => {
        if (!live) return;
        const versions = run.versions.map((v) => v.version);
        setLoaded({ run, cycles: cycles.cycles, tried: tried.tried });
        setVersion(versions.at(-1) ?? 0);
        setCompare(versions.at(-2) ?? null);
        setCycleIndex(cycles.cycles.at(-1)?.index ?? null);
      })
      .catch((err) => live && setRunError(errorText(err, t("brainLab.errors.requestFailed"))));
    return () => { live = false; };
  }, [runId, reload, t]);

  const page = (...body: ReactNode[]) => (
    <div className="mx-auto max-w-[1600px] space-y-5 p-4 sm:p-6">
      <header className="border-b pb-4">
        <h1 className="text-2xl font-semibold">{t("brainLab.title")}</h1>
        <p className="mt-1 text-sm text-muted-foreground">{t("brainLab.subtitle")}</p>
      </header>
      {body}
    </div>
  );
  const loading = <p key="loading" className="text-sm text-muted-foreground">{t("brainLab.loading")}</p>;

  if (runsError) return page(<Alert key="alert" message={runsError} onRetry={refresh} />);
  if (!runs) return page(loading);
  if (runs.length === 0) {
    return page(
      <section key="empty" className="space-y-2 rounded-xl border bg-card p-5 text-sm shadow-sm">
        <h2 className="font-medium">{t("brainLab.empty.title")}</h2>
        <p>{t("brainLab.empty.body")}</p>
        <pre className="overflow-x-auto rounded-md border bg-muted/30 p-3 text-xs"><code>{START_COMMAND}</code></pre>
        <p className="text-muted-foreground">{t("brainLab.empty.slow")}</p>
      </section>,
    );
  }

  const picker = <RunPicker key="picker" runs={runs} runId={runId} onRun={setRunId} onRefresh={refresh} />;
  if (runError) return page(picker, <Alert key="alert" message={runError} onRetry={refresh} />);
  // A refetch keeps the open run on screen; another run's data never shows under this one's name.
  const data = loaded?.run.run_id === runId ? loaded : null;
  if (!data) return page(picker, loading);

  const { run, cycles, tried } = data;
  const cycle = cycles.find((c) => c.index === cycleIndex) ?? null;
  const ruleSet = (v: number | null) => run.versions.find((x) => x.version === v)?.rule_set ?? null;
  const current = ruleSet(version);
  // Picking the compared version as the open one leaves nothing to compare.
  const against = compare === version ? null : compare;
  const panels: Record<Tab, () => ReactNode> = {
    graph: () => (current ? <DecisionGraph ruleSet={current} rows={cycle?.rows ?? []} /> : null),
    diff: () => (current ? <RuleDiffView before={ruleSet(against)} after={current} /> : null),
    replay: () => <BrainReplay key={run.run_id} run={run} cycle={cycle} />,
  };

  return page(
    picker,
    <BrainHeader
      key="header"
      run={run}
      promotable={runs.find((r) => r.run_id === run.run_id)?.promotable ?? false}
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
    />,
    isStopped(run.state) ? (
      <div key="stopped" role="status" className="space-y-1 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm">
        <p>{`${run.state === "out" ? t("brainLab.stopped.out") : t("brainLab.stopped.failed")} ${t("brainLab.stopped.noValidation")}`}</p>
        {run.error ? <p className="font-mono text-xs">{t("brainLab.stopped.error", { message: run.error })}</p> : null}
      </div>
    ) : null,
    <div key="panes" className="grid gap-4 lg:grid-cols-[minmax(0,240px)_minmax(0,1fr)_minmax(0,340px)]">
      <DataPanel run={run} tried={tried} />
      <div className="min-w-0 rounded-xl border bg-card shadow-sm">
        <div className="flex flex-wrap items-center gap-1 border-b p-2">
          <div role="tablist" className="flex flex-wrap items-center gap-1">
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
          {cycle && cycle.version !== version ? (
            <span className="ms-auto text-xs text-muted-foreground">{t("brainLab.measuredUnder", { version: cycle.version })}</span>
          ) : null}
        </div>
        <div id="brain-tabpanel" role="tabpanel" aria-labelledby={`brain-tab-${tab}`}>
          {panels[tab]()}
        </div>
      </div>
      <ReviewPanel cycle={cycle} />
    </div>,
  );
}

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle } from "lucide-react";
import { api } from "@/lib/api";
import { isStopped, jobActive, type BrainCycle, type BrainJob, type BrainRun, type BrainRunSummary, type TriedEntry } from "@/lib/brain";
import { BrainHeader, RunPicker } from "@/components/brain/BrainHeader";
import { BrainReplay } from "@/components/brain/BrainReplay";
import { DataPanel } from "@/components/brain/DataPanel";
import { DecisionGraph } from "@/components/brain/DecisionGraph";
import { ReviewPanel } from "@/components/brain/ReviewPanel";
import { RuleDiffView } from "@/components/brain/RuleDiffView";
import { StartRunForm } from "@/components/brain/StartRunForm";
import { useBrainJob } from "@/components/brain/useBrainJob";
import { cn } from "@/lib/utils";

const START_COMMAND = "tradex-brain run --strategy sma_cross --symbols RELIANCE,TCS,INFY --from 2024-01-01 --to 2026-12-17";
const TABS = ["graph", "replay", "diff"] as const;
type Tab = (typeof TABS)[number];
type Loaded = { run: BrainRun; cycles: BrainCycle[]; tried: TriedEntry[]; jobs: BrainJob[] };

const errorText = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);

function Alert({ message, onRetry }: { message: string; onRetry?: () => void }) {
  const { t } = useTranslation();
  return (
    <div role="alert" className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger">
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      <span className="flex-1">{message}</span>
      {onRetry ? <button type="button" onClick={onRetry} className="rounded-md border border-danger/40 px-3 py-1 text-sm">{t("brainLab.retry")}</button> : null}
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
  const [discarding, setDiscarding] = useState(false);
  const openRun = useRef<string | null>(null); // the run the pickers were last set for

  /** Refetch the run list and the open run (Refresh, Retry, a settled job). No polling. */
  const refresh = useCallback(() => setReload((n) => n + 1), []);
  const jobs = useBrainJob((job) => {
    // A finished start_run names the run it created: open it.
    if (job.kind === "start_run" && job.state === "done" && job.run_id) setRunId(job.run_id);
    refresh();
  }, t("brainLab.errors.requestFailed"));
  const { leaveRun, track } = jobs;
  useEffect(() => leaveRun(), [runId, leaveRun]);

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
    Promise.all([api.getBrainRun(runId), api.getBrainCycles(runId), api.getBrainTried(runId), api.getBrainRunJobs(runId)])
      .then(([run, cycles, tried, runJobs]) => {
        if (!live) return;
        const versions = run.versions.map((v) => v.version);
        // A refetch of the same run keeps what the user picked while it still exists.
        const fresh = openRun.current !== run.run_id;
        openRun.current = run.run_id;
        setLoaded({ run, cycles: cycles.cycles, tried: tried.tried, jobs: runJobs.jobs });
        setVersion((v) => (fresh || !versions.includes(v) ? versions.at(-1) ?? 0 : v));
        setCompare((c) => (fresh || (c != null && !versions.includes(c)) ? versions.at(-2) ?? null : c));
        setCycleIndex((i) => (fresh || !cycles.cycles.some((c) => c.index === i) ? cycles.cycles.at(-1)?.index ?? null : i));
        // getBrainRunJobs failing fails the whole load on purpose: without the job list the page cannot
    // tell whether a job is in flight, and enabling the actions then could enqueue a duplicate.
    // A job left in flight (say, before a reload) is followed the same way as one posted here.
        const active = runJobs.jobs.find(jobActive);
        if (active) track(active);
      })
      .catch((err) => live && setRunError(errorText(err, t("brainLab.errors.requestFailed"))));
    return () => { live = false; };
  }, [runId, reload, t, track]);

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
  // What the job queue is doing; nothing runs unless the worker is up, so the line says how to start it.
  const jobLines = [
    jobs.job ? (
      <p key="job" role="status" className="rounded-lg border bg-muted/30 p-3 text-sm">
        {t("brainLab.jobs.active", { kind: jobs.job.kind, state: jobs.job.state })}{" "}
        <span className="text-muted-foreground">{t("brainLab.jobs.workerHint")} <code>tradex-brain worker</code></span>
      </p>
    ) : null,
    jobs.error ? <Alert key="job-error" message={jobs.error} /> : null,
  ];
  const startForm = (open: boolean) => (
    <StartRunForm key="start" open={open} disabled={jobs.job != null} onSubmit={(payload) => void jobs.submit("start_run", null, payload)} />
  );

  if (runsError && !runs) return page(<Alert key="alert" message={runsError} onRetry={refresh} />);
  if (!runs) return page(loading);
  if (runs.length === 0) {
    return page(
      <section key="empty" className="space-y-2 rounded-xl border bg-card p-5 text-sm shadow-sm">
        <h2 className="font-medium">{t("brainLab.empty.title")}</h2>
        <p>{t("brainLab.empty.body")}</p>
        <pre className="overflow-x-auto rounded-md border bg-muted/30 p-3 text-xs"><code>{START_COMMAND}</code></pre>
        <p className="text-muted-foreground">{t("brainLab.empty.slow")}</p>
      </section>,
      startForm(true),
      ...jobLines,
    );
  }

  const top = [
    <RunPicker key="picker" runs={runs} runId={runId} onRun={setRunId} onRefresh={refresh} />,
    startForm(false),
    // A later Refresh that fails keeps the open run on screen under the alert.
    runsError ? <Alert key="runs-alert" message={runsError} onRetry={refresh} /> : null,
    ...jobLines,
  ];
  if (runError) return page(...top, <Alert key="alert" message={runError} onRetry={refresh} />);
  // A refetch keeps the open run on screen; another run's data never shows under this one's name.
  const data = loaded?.run.run_id === runId ? loaded : null;
  if (!data) return page(...top, loading);

  const { run, cycles, tried } = data;
  // Work is accepted only by a running run with nothing already queued or in progress.
  const canAct = run.state === "running" && jobs.job == null && !data.jobs.some(jobActive);
  const discard = async (proposalId: string) => {
    if (discarding) return;
    setDiscarding(true);
    jobs.setError(null);
    try {
      await api.discardBrainProposal(proposalId);
      refresh();
    } catch (err) {
      jobs.setError(errorText(err, t("brainLab.errors.requestFailed")));
    } finally {
      setDiscarding(false);
    }
  };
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
    ...top,
    <BrainHeader
      key="header"
      run={run}
      promotable={runs.find((r) => r.run_id === run.run_id)?.promotable ?? false}
      canAct={canAct}
      onRunSlice={() => void jobs.submit("run_slice", run.run_id)}
      onFinalValidate={() => void jobs.submit("final_validate", run.run_id)}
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
    run.state === "running" && cycles.some((c) => c.proposals.some((x) => x.status === "proposed")) ? (
      <p key="test-first" role="note" className="rounded-lg border bg-muted/30 p-3 text-sm text-muted-foreground">{t("brainLab.jobs.testFirstHint")}</p>
    ) : null,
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
      <ReviewPanel
        cycle={cycle}
        canAct={canAct}
        discarding={discarding}
        onTest={(proposalId) => void jobs.submit("test_proposal", run.run_id, { proposal_id: proposalId })}
        onDiscard={(proposalId) => void discard(proposalId)}
      />
    </div>,
  );
}

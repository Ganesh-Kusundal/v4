import { useTranslation } from "react-i18next";
import { MetricsCard } from "@/components/chat/MetricsCard";
import { diffText, fixed2, lowSample, type BrainCycle, type BrainProposal, type Scorecard } from "@/lib/brain";
import { formatMetricVal } from "@/lib/formatters";
import { cn } from "@/lib/utils";

const HEADING = "text-xs font-medium uppercase tracking-wide text-muted-foreground";
const NUM = "text-end font-mono tabular-nums";

/** A ledger scorecard under the metric keys the shared formatter knows; values untouched. */
const asMetrics = (sc: Scorecard) => ({
  net_profit: sc.net_pnl, win_rate: sc.win_rate, expectancy: sc.expectancy,
  profit_factor: sc.profit_factor, num_round_trips: sc.round_trips, total_fees: sc.fees,
});
const pct = (v: number | null) => (v == null ? "—" : `${fixed2(v)}%`); // already a percentage in the ledger

interface Actions {
  /** The run accepts work now (running, no job in flight): gates Test, which writes a job. */
  canAct: boolean;
  /** A discard is in flight. Discard writes no job, so only this gates it. */
  discarding: boolean;
  onTest: (proposalId: string) => void;
  onDiscard: (proposalId: string) => void;
}

function ProposalCard({ p, canAct, discarding, onTest, onDiscard }: { p: BrainProposal } & Actions) {
  const { t } = useTranslation();
  const field = (label: string, value: string) => (
    <div>
      <dt className="text-muted-foreground">{label}</dt>
      <dd>{value || "—"}</dd>
    </div>
  );
  return (
    <article aria-labelledby={`brain-proposal-${p.proposal_id}`} className="space-y-2 rounded-lg border p-3 text-xs">
      <header className="flex flex-wrap items-center gap-2">
        <h3 id={`brain-proposal-${p.proposal_id}`} className="font-medium">{t("brainLab.review.proposal", { id: p.proposal_id })}</h3>
        <span className="rounded-full border px-2 py-0.5">{p.source}</span>
        <span className="ms-auto rounded-full bg-muted px-2 py-0.5 font-medium">{p.status}</span>
      </header>
      <dl className="space-y-1.5">
        {field(t("brainLab.review.diagnosis"), p.diagnosis)}
        {field(t("brainLab.review.hypothesis"), p.hypothesis)}
        <div>
          <dt className="text-muted-foreground">{t("brainLab.review.diff")}</dt>
          <dd className="font-mono">{diffText(p.diff) || "—"}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{t("brainLab.review.testResult")}</dt>
          <dd>
            {p.trial ? (
              <dl className="grid grid-cols-2 gap-x-3">
                <dt>{t("brainLab.review.trialNet")}</dt><dd className={NUM}>{formatMetricVal("net_profit", p.trial.scorecard.net_pnl)}</dd>
                <dt>{t("brainLab.review.stressNet")}</dt><dd className={NUM}>{formatMetricVal("net_profit", p.trial.stress_scorecard.net_pnl)}</dd>
                <dt>{t("brainLab.review.trips")}</dt><dd className={NUM}>{formatMetricVal("num_round_trips", p.trial.scorecard.round_trips)}</dd>
                <dt>{t("brainLab.review.sharpe")}</dt><dd className={NUM}>{formatMetricVal("sharpe", p.trial.sharpe)}</dd>
              </dl>
            ) : t("brainLab.review.notTested")}
          </dd>
        </div>
        {field(t("brainLab.review.reason"), p.reason)}
      </dl>
      {/* Only a proposal nobody has acted on yet can be tested or discarded. */}
      {p.status === "proposed" ? (
        <div className="flex gap-1.5">
          <button type="button" disabled={!canAct} onClick={() => onTest(p.proposal_id)} className="rounded-md border px-2.5 py-1 disabled:opacity-50">{t("brainLab.review.test")}</button>
          <button type="button" disabled={discarding} onClick={() => onDiscard(p.proposal_id)} className="rounded-md border px-2.5 py-1 disabled:opacity-50">{t("brainLab.review.discard")}</button>
        </div>
      ) : null}
    </article>
  );
}

/** Right pane: the open slice's scorecard, its diagnostic table (worst contexts first, as stored) and its proposals. */
export function ReviewPanel({ cycle, ...actions }: { cycle: BrainCycle | null } & Actions) {
  const { t } = useTranslation();
  if (!cycle) return <p className="text-sm text-muted-foreground">{t("brainLab.noSlices")}</p>;
  const skipped = Object.entries(cycle.skipped_by_reason);
  const cols = ["context", "n", "wins", "net", "avgWin", "avgLoss", "fees", "worstMae"] as const;

  return (
    <aside className="space-y-4 text-sm">
      <section className="space-y-2">
        <h2 className={HEADING}>{t("brainLab.review.scorecard")}</h2>
        <MetricsCard metrics={asMetrics(cycle.scorecard)} keys={Object.keys(asMetrics(cycle.scorecard))} />
        <p className="text-xs">
          <span className="text-muted-foreground">{t("brainLab.review.maxDrawdown")}: </span>
          <span className="font-mono tabular-nums">{pct(cycle.scorecard.max_drawdown_pct)}</span>
        </p>
        {skipped.length ? (
          <p className="text-xs">
            <span className="text-muted-foreground">{t("brainLab.review.skipped")}: </span>
            <span className="font-mono">{skipped.map(([reason, count]) => `${reason}: ${count}`).join(", ")}</span>
          </p>
        ) : null}
      </section>

      <section className="space-y-2">
        <h2 className={HEADING}>{t("brainLab.review.diagnostics")}</h2>
        <div className="overflow-x-auto">
          <table aria-label={t("brainLab.review.diagnostics")} className="w-full text-xs">
            <thead>
              <tr className="text-muted-foreground">
                {cols.map((c) => <th key={c} scope="col" className={cn("font-medium", c === "context" ? "text-start" : "text-end")}>{t(`brainLab.review.cols.${c}`)}</th>)}
              </tr>
            </thead>
            <tbody>
              {cycle.rows.map((r) => (
                <tr key={`${r.dimension}:${r.bucket}`} className={cn(lowSample(r.n) && "text-muted-foreground opacity-60")}>
                  <th scope="row" className="text-start font-normal">
                    {`${r.dimension}: ${r.bucket}`}
                    {lowSample(r.n) ? <span className="ms-1 italic">({t("brainLab.graph.lowSample")})</span> : null}
                  </th>
                  <td className={NUM}>{r.n}</td>
                  <td className={NUM}>{r.wins}</td>
                  <td className={NUM}>{formatMetricVal("net_profit", r.net_pnl)}</td>
                  <td className={NUM}>{formatMetricVal("avg_win", r.avg_win)}</td>
                  <td className={NUM}>{formatMetricVal("avg_loss", r.avg_loss)}</td>
                  <td className={NUM}>{formatMetricVal("total_fees", r.fees)}</td>
                  <td className={NUM}>{fixed2(r.worst_mae)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="space-y-2">
        <h2 className={HEADING}>{t("brainLab.review.proposals")}</h2>
        {cycle.proposals.length
          ? cycle.proposals.map((p) => <ProposalCard key={p.proposal_id} p={p} {...actions} />)
          : <p className="text-muted-foreground">{t("brainLab.review.noProposals")}</p>}
      </section>
    </aside>
  );
}

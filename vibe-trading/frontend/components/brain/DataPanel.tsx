import { useTranslation } from "react-i18next";
import { criterionText, diffText, fixed2, isStopped, type BrainRun, type TriedEntry } from "@/lib/brain";
import { cn } from "@/lib/utils";

const HEADING = "text-xs font-medium uppercase tracking-wide text-muted-foreground";

/** Left pane: what the run was given, its survivorship caveat, the final validation, and every idea tried (rejected ones marked). */
export function DataPanel({ run, tried }: { run: BrainRun; tried: TriedEntry[] }) {
  const { t } = useTranslation();
  const { config } = run;
  const facts: [string, string][] = [
    [t("brainLab.data.symbols"), config.symbols.join(", ")],
    [t("brainLab.data.timeframe"), config.timeframe],
    [t("brainLab.data.window"), t("brainLab.data.range", { start: config.start, end: config.end })],
    [t("brainLab.data.slicing"), t("brainLab.data.slicingValue", { train: config.train_days, slice: config.slice_days, holdout: config.holdout_days })],
    [t("brainLab.data.squareOff"), run.hard_rails.square_off],
    [t("brainLab.data.state"), run.state],
    [t("brainLab.data.wall"), run.wall_seconds == null ? "—" : t("brainLab.data.seconds", { seconds: fixed2(run.wall_seconds) })],
  ];

  return (
    <aside className="space-y-4 text-sm">
      <section className="space-y-2">
        <h2 className={HEADING}>{t("brainLab.data.title")}</h2>
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
          {facts.map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="break-words">{value}</dd>
            </div>
          ))}
        </dl>
        <p className="rounded-md border border-warning/30 bg-warning/5 p-2 text-xs">
          <span className="font-medium">{t("brainLab.data.survivorship")}: </span>
          <span>{run.survivorship_note}</span>
        </p>
      </section>

      <section className="space-y-2">
        <h2 className={HEADING}>{t("brainLab.final.title")}</h2>
        {run.final_report ? (
          <>
            <table aria-label={t("brainLab.final.title")} className="w-full text-xs">
              <thead>
                <tr className="text-muted-foreground">
                  <th scope="col" className="text-start font-medium">{t("brainLab.final.criterion")}</th>
                  <th scope="col" className="text-end font-medium">{t("brainLab.final.threshold")}</th>
                  <th scope="col" className="text-end font-medium">{t("brainLab.final.value")}</th>
                  <th scope="col" className="text-end font-medium">{t("brainLab.final.result")}</th>
                </tr>
              </thead>
              <tbody>
                {run.final_report.criteria.map((c) => (
                  <tr key={c.name}>
                    <td className="font-mono">{c.name}</td>
                    <td className="text-end tabular-nums">{criterionText(c.name, c.threshold)}</td>
                    <td className="text-end tabular-nums">{criterionText(c.name, c.value)}</td>
                    <td className={cn("text-end font-medium", c.passed ? "text-success" : "text-danger")}>
                      {c.passed ? t("brainLab.final.pass") : t("brainLab.final.fail")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className={cn("font-medium", run.final_report.passed ? "text-success" : "text-danger")}>
              {t("brainLab.final.verdict", { verdict: run.final_report.passed ? t("brainLab.final.passed") : t("brainLab.final.notPassed") })}
            </p>
          </>
        ) : (
          <p className="text-muted-foreground">{isStopped(run.state) ? t("brainLab.final.cannotRun") : t("brainLab.final.notRun")}</p>
        )}
        {run.holdout_used ? <p className="text-xs text-muted-foreground">{t("brainLab.final.holdoutUsed")}</p> : null}
      </section>

      <section className="space-y-2">
        <h2 id="brain-tried" className={HEADING}>{t("brainLab.tried.title")}</h2>
        {tried.length ? (
          <ul aria-labelledby="brain-tried" className="space-y-1.5">
            {tried.map((entry, i) => {
              const rejected = entry.status === "rejected";
              return (
                <li key={i} data-rejected={rejected} className={cn("rounded-md border p-2 text-xs", rejected && "border-danger/30 bg-danger/5")}>
                  <p className="flex items-center gap-2">
                    <span className="min-w-0 flex-1 break-words font-mono">{diffText(entry.diff) || "—"}</span>
                    <span className={cn("rounded-full px-2 py-0.5 font-medium", rejected ? "bg-danger/10 text-danger" : "bg-muted")}>{entry.status}</span>
                  </p>
                  {entry.reason ? <p className="text-muted-foreground">{entry.reason}</p> : null}
                  {entry.cycle != null ? <p className="text-muted-foreground">{t("brainLab.tried.cycle", { cycle: entry.cycle })}</p> : null}
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="text-muted-foreground">{t("brainLab.tried.none")}</p>
        )}
      </section>
    </aside>
  );
}

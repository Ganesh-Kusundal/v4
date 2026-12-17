import { useTranslation } from "react-i18next";
import { formatInrCurrency } from "../../../shared/format.ts";
import type { BrainCycle, BrainRun, BrainRunSummary } from "@/lib/brain";
import { cn } from "@/lib/utils";

const FIELD = "rounded-md border bg-background px-3 py-2";
const BUTTON = "rounded-md border px-3 py-1.5 text-sm disabled:opacity-50";
/** The three strategies a run can be about (spec 2026-12-17 §5), in the header's order. */
const PROFILES = ["sma_cross", "bracket_breakout", "mean_reversion"] as const;
const PCT = new Intl.NumberFormat("en-IN", { style: "percent", maximumFractionDigits: 2 });

/** The run picker and Refresh: kept on screen even when the open run failed to load. */
export function RunPicker({ runs, runId, onRun, onRefresh }: {
  runs: BrainRunSummary[];
  runId: string | null;
  onRun: (runId: string) => void;
  onRefresh: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1 text-sm">
        <span>{t("brainLab.run")}</span>
        <select value={runId ?? ""} onChange={(e) => onRun(e.target.value)} className={FIELD}>
          {runs.map((r) => (
            <option key={r.run_id} value={r.run_id}>{t("brainLab.runOption", { id: r.run_id, strategy: r.strategy_id, state: r.state })}</option>
          ))}
        </select>
      </label>
      <button type="button" onClick={onRefresh} className={cn(BUTTON, "py-2")}>{t("brainLab.refresh")}</button>
    </div>
  );
}

interface Props {
  run: BrainRun;
  promotable: boolean;
  /** The run accepts work now (running, no job in flight). */
  canAct: boolean;
  onRunSlice: () => void;
  onFinalValidate: () => void;
  version: number;
  onVersion: (version: number) => void;
  compare: number | null;
  onCompare: (version: number | null) => void;
  cycles: BrainCycle[];
  cycleIndex: number | null;
  onCycle: (index: number) => void;
}

/**
 * Profile, version and slice pickers, the run's hard rails as read-only pills, and the actions.
 * The profile buttons stay disabled (a new run is started from `StartRunForm`); the two actions
 * write jobs and are enabled only while the run accepts work. Promotion is not in this build.
 * The run picker is `RunPicker`, rendered by the page so a run that fails to load can be left.
 */
export function BrainHeader({ run, promotable, canAct, onRunSlice, onFinalValidate, version, onVersion, compare, onCompare, cycles, cycleIndex, onCycle }: Props) {
  const { t } = useTranslation();
  const rails = run.hard_rails;
  const pills = [
    [t("brainLab.rails.capital"), formatInrCurrency(rails.capital, 0)],
    [t("brainLab.rails.maxDrawdown"), PCT.format(rails.max_drawdown)],
    [t("brainLab.rails.costs"), rails.costs],
  ];

  return (
    <section className="space-y-3 rounded-xl border bg-card p-4 shadow-sm">
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label={t("brainLab.profile")} className="flex flex-wrap items-center gap-1">
          <span className="me-1 text-sm text-muted-foreground">{t("brainLab.profile")}</span>
          {PROFILES.map((id) => (
            <button
              key={id}
              type="button"
              disabled
              aria-pressed={run.strategy_id === id}
              className={cn(BUTTON, run.strategy_id === id && "border-primary bg-primary/10 font-medium text-primary")}
            >
              {t(`brainLab.profiles.${id}`)}
            </button>
          ))}
          <button type="button" disabled aria-describedby="brain-no-options" className={BUTTON}>{t("brainLab.profiles.optionsSelling")}</button>
          <button type="button" disabled aria-describedby="brain-no-options" className={BUTTON}>{t("brainLab.profiles.optionsBuying")}</button>
          <span id="brain-no-options" className="text-xs text-muted-foreground">{t("brainLab.noOptions")}</span>
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <label className="grid gap-1 text-sm">
          <span>{t("brainLab.version")}</span>
          <select value={version} onChange={(e) => onVersion(Number(e.target.value))} className={FIELD}>
            {run.versions.map((v) => <option key={v.version} value={v.version}>{`v${v.version}`}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          <span>{t("brainLab.compare")}</span>
          <select value={compare ?? ""} onChange={(e) => onCompare(e.target.value === "" ? null : Number(e.target.value))} className={FIELD}>
            <option value="">{t("brainLab.compareNone")}</option>
            {run.versions.filter((v) => v.version !== version).map((v) => <option key={v.version} value={v.version}>{`v${v.version}`}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          <span>{t("brainLab.slice")}</span>
          <select value={cycleIndex ?? ""} onChange={(e) => onCycle(Number(e.target.value))} disabled={!cycles.length} className={FIELD}>
            {cycles.length ? null : <option value="">{t("brainLab.noSlices")}</option>}
            {cycles.map((c) => (
              <option key={c.cycle_id} value={c.index}>
                {t("brainLab.sliceOption", { index: c.index, start: c.window.start, end: c.window.end, version: c.version })}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label={t("brainLab.constraints")} className="flex flex-wrap items-center gap-1.5 text-xs">
          {pills.map(([label, value]) => (
            <span key={label} className="inline-flex items-center gap-1 rounded-full border bg-muted/40 px-2.5 py-1">
              <span className="text-muted-foreground">{label}</span>
              <span className="font-medium tabular-nums">{value}</span>
            </span>
          ))}
        </div>
        <div role="group" aria-label={t("brainLab.actions")} className="ms-auto flex flex-wrap items-center gap-1.5">
          <button type="button" disabled={!canAct} onClick={onRunSlice} className={BUTTON}>{t("brainLab.runSlice")}</button>
          <button type="button" disabled={!canAct} onClick={onFinalValidate} className={BUTTON}>{t("brainLab.finalValidation")}</button>
          {/* Promotion is not in this build: the button stays disabled; the run's flag is shown as text. */}
          <button type="button" disabled aria-describedby="brain-promotable" className={BUTTON}>{t("brainLab.promote")}</button>
          <span id="brain-promotable" className="text-xs text-muted-foreground">
            {t("brainLab.promotable", { value: promotable ? t("brainLab.yes") : t("brainLab.no") })}
          </span>
        </div>
      </div>
    </section>
  );
}

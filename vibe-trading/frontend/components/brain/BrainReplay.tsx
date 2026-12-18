import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, type PriceBar, type RunData } from "@/lib/api";
import type { BrainCycle, BrainRun } from "@/lib/brain";
import { ReplayPanel } from "@/components/backtest/ReplayPanel";

const NO_INDICATORS = {};
const NO_LEVELS: never[] = [];
/** An IST date as UTC epoch seconds: the start of that day, or its last second. */
const istEpoch = (day: string, endOfDay: boolean) => Date.parse(`${day}T${endOfDay ? "23:59:59" : "00:00:00"}+05:30`) / 1000;

/**
 * Replay tab: the existing day replay over the lake's bars for one symbol of the run across the open
 * slice's window. The ledger stores no fills, so the replay run carries none: the panel plays bars only.
 */
export function BrainReplay({ run, cycle }: { run: BrainRun; cycle: BrainCycle | null }) {
  const { t } = useTranslation();
  const [symbol, setSymbol] = useState(run.config.symbols[0] ?? "");
  const [bars, setBars] = useState<{ key: string; bars: PriceBar[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selectedDay, setSelectedDay] = useState<string | null>(null);
  const key = cycle && symbol ? `${run.run_id}|${symbol}|${cycle.index}` : null;

  useEffect(() => {
    if (!cycle || !symbol || !key) {
      setError(null); // an error about another slice's bars does not belong to "no slice"
      return;
    }
    const ctrl = new AbortController();
    setError(null);
    setSelectedDay(null);
    api.getChartHistory(`NSE:${symbol}`, {
      interval: run.config.timeframe,
      from: istEpoch(cycle.window.start, false),
      to: istEpoch(cycle.window.end, true),
    }, ctrl.signal)
      .then((res) => setBars({ key, bars: res.bars.map((b) => ({ ...b, time: String(b.time) })) }))
      .catch((err) => { if (!ctrl.signal.aborted) setError(err instanceof Error ? err.message : t("brainLab.errors.requestFailed")); });
    return () => ctrl.abort();
  }, [run, cycle, symbol, key, t]);

  const replayRun = useMemo<RunData>(() => ({ run_id: run.run_id, status: "completed" }), [run]);
  const shown = bars?.key === key ? bars.bars : null;
  const muted = (text: string) => <p className="text-sm text-muted-foreground">{text}</p>;

  return (
    <div className="space-y-2 p-4">
      <label className="inline-grid gap-1 text-sm">
        <span>{t("brainLab.replay.symbol")}</span>
        <select value={symbol} onChange={(e) => setSymbol(e.target.value)} className="rounded-md border bg-background px-3 py-2">
          {run.config.symbols.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
      </label>
      <p className="text-xs text-muted-foreground">{t("brainLab.replay.note")}</p>
      {error ? <p role="alert" className="text-sm text-danger">{t("brainLab.replay.failed", { message: error })}</p> : null}
      {!cycle ? muted(t("brainLab.noSlices"))
        : !shown ? (error ? null : muted(t("brainLab.loading")))
        : shown.length === 0 ? muted(t("brainLab.replay.noBars"))
        : (
          <ReplayPanel
            key={key}
            run={replayRun}
            bars={shown}
            indicatorSeries={NO_INDICATORS}
            selectedDay={selectedDay}
            onSelectDay={setSelectedDay}
            instrument={`NSE:${symbol}`}
            interval={run.config.timeframe}
            levels={NO_LEVELS}
          />
        )}
    </div>
  );
}

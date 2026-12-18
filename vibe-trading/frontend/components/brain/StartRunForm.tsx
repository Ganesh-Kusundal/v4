import { useEffect, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { api } from "@/lib/api";
import { parseSymbols } from "@/lib/brain";

const FIELD = "rounded-md border bg-background px-3 py-2";
const TIMEFRAMES = ["1m", "5m", "15m"];
const PROPOSERS = ["neighbour", "model"] as const;

/**
 * Starts a walk-forward run by writing a `start_run` job; the worker runs it. Strategies come
 * from the menu route. Collapsed behind "New run" unless `open` (the empty ledger).
 */
export function StartRunForm({ open = false, disabled, onSubmit }: {
  open?: boolean;
  disabled: boolean;
  onSubmit: (payload: Record<string, unknown>) => void;
}) {
  const { t } = useTranslation();
  const [shown, setShown] = useState(open);
  const [strategies, setStrategies] = useState<string[] | null>(null);
  const [menuError, setMenuError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [values, setValues] = useState({ strategy_id: "", symbols: "", start: "", end: "", timeframe: "5m", proposer: "neighbour" });
  const set = (patch: Partial<typeof values>) => setValues((v) => ({ ...v, ...patch }));

  useEffect(() => {
    if (!shown || strategies) return;
    let live = true;
    api.getBrainMenu()
      .then((res) => {
        if (!live) return;
        const ids = Object.keys(res.grids);
        setStrategies(ids);
        setValues((v) => ({ ...v, strategy_id: v.strategy_id || ids[0] || "" }));
      })
      .catch((err) => live && setMenuError(err instanceof Error ? err.message : t("brainLab.errors.requestFailed")));
    return () => { live = false; };
  }, [shown, strategies, t]);

  if (!shown) {
    return (
      <button type="button" aria-expanded={false} onClick={() => setShown(true)} className="rounded-md border px-3 py-2 text-sm">
        {t("brainLab.start.open")}
      </button>
    );
  }

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const { symbols, ...rest } = values;
    const list = parseSymbols(symbols);
    // ISO dates compare as strings.
    const problem = list.length === 0 ? t("brainLab.start.errors.symbols")
      : values.end < values.start ? t("brainLab.start.errors.range") : null;
    setFormError(problem);
    if (!problem) onSubmit({ ...rest, symbols: list });
  };

  return (
    <form aria-label={t("brainLab.start.title")} onSubmit={submit} className="space-y-3 rounded-xl border bg-card p-4 text-sm shadow-sm">
      <h2 className="font-medium">{t("brainLab.start.title")}</h2>
      <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <label className="grid gap-1">
          <span>{t("brainLab.start.strategy")}</span>
          <select required value={values.strategy_id} onChange={(e) => set({ strategy_id: e.target.value })} disabled={!strategies?.length} className={FIELD}>
            {(strategies ?? []).map((id) => <option key={id} value={id}>{t(`brainLab.profiles.${id}` as never, { defaultValue: id })}</option>)}
          </select>
        </label>
        <label className="grid gap-1">
          <span>{t("brainLab.start.symbols")}</span>
          <input required value={values.symbols} onChange={(e) => set({ symbols: e.target.value })} placeholder="RELIANCE,TCS,INFY" className={FIELD} />
        </label>
        <label className="grid gap-1">
          <span>{t("brainLab.start.from")}</span>
          <input required type="date" value={values.start} onChange={(e) => set({ start: e.target.value })} className={FIELD} />
        </label>
        <label className="grid gap-1">
          <span>{t("brainLab.start.to")}</span>
          <input required type="date" value={values.end} onChange={(e) => set({ end: e.target.value })} className={FIELD} />
        </label>
        <label className="grid gap-1">
          <span>{t("brainLab.start.timeframe")}</span>
          <select value={values.timeframe} onChange={(e) => set({ timeframe: e.target.value })} className={FIELD}>
            {TIMEFRAMES.map((tf) => <option key={tf} value={tf}>{tf}</option>)}
          </select>
        </label>
        <label className="grid gap-1">
          <span>{t("brainLab.start.proposer")}</span>
          <select value={values.proposer} onChange={(e) => set({ proposer: e.target.value })} className={FIELD}>
            {PROPOSERS.map((p) => <option key={p} value={p}>{t(`brainLab.start.proposers.${p}`)}</option>)}
          </select>
        </label>
      </div>
      {menuError ? <p role="alert" className="text-danger">{menuError}</p> : null}
      {formError ? <p role="alert" className="text-danger">{formError}</p> : null}
      <button type="submit" disabled={disabled || !values.strategy_id} className="rounded-md bg-primary px-4 py-2 font-medium text-primary-foreground disabled:opacity-50">
        {t("brainLab.start.submit")}
      </button>
    </form>
  );
}

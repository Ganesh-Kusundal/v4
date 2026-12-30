import type { FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Play, RotateCcw } from "lucide-react";
import type { BacktestStrategy } from "@/lib/api";
import { STYLE_PRESETS, type LabStyle } from "@/lib/backtestStyles";

export interface SetupValues {
  symbol: string;
  style: LabStyle;
  interval: string;
  strategyId: string;
  /** Parameter inputs as typed, keyed by the server's param name. */
  params: Record<string, string>;
  capital: string;
  /** IST dates, YYYY-MM-DD. */
  fromDate: string;
  toDate: string;
  /** Optional limits as typed; blank leaves the server default. */
  riskPct: string;
  maxOrderValue: string;
  maxDailyLoss: string;
  /** The plan's `fill_model`: which price a triggered stop takes. */
  fillModel: "simulated" | "stress";
}

/** The inputs the page checks before submitting. */
export type AmountField = "capital" | "riskPct" | "maxOrderValue" | "maxDailyLoss";

interface Props {
  values: SetupValues;
  strategies: BacktestStrategy[] | null;
  strategiesError: string | null;
  /** Shown under the input it names; the page refuses to submit while any is set. */
  errors?: Partial<Record<AmountField, string>>;
  submitting: boolean;
  onChange: (patch: Partial<SetupValues>) => void;
  onSubmit: () => void;
  onReset: () => void;
}

const FIELD = "rounded-md border bg-background px-3 py-2";

/** The run form. Presentational: the page owns style/strategy rules and builds the body with planFor. */
export function SetupBar({ values, strategies, strategiesError, errors = {}, submitting, onChange, onSubmit, onReset }: Props) {
  const { t } = useTranslation();
  const preset = STYLE_PRESETS[values.style];
  const strategy = strategies?.find((s) => s.id === values.strategyId);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onSubmit();
  };

  const amount = (name: AmountField, label: string) => (
    <div className="grid content-start gap-1 text-sm">
      <label className="grid gap-1">
        <span>{label}</span>
        <input
          value={values[name]}
          onChange={(e) => onChange({ [name]: e.target.value })}
          inputMode="decimal"
          aria-invalid={errors[name] ? true : undefined}
          aria-describedby={errors[name] ? `lab-${name}-error` : undefined}
          className={FIELD}
        />
      </label>
      {errors[name] ? <span id={`lab-${name}-error`} className="text-xs text-danger">{errors[name]}</span> : null}
    </div>
  );

  return (
    <form onSubmit={submit} className="rounded-xl border bg-card p-5 shadow-sm">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <label className="grid gap-1 text-sm">
          <span>{t("backtestLab.symbol")}</span>
          <input value={values.symbol} onChange={(e) => onChange({ symbol: e.target.value })} className={FIELD} />
        </label>
        <label className="grid gap-1 text-sm">
          <span>{t("backtestLab.style")}</span>
          <select value={values.style} onChange={(e) => onChange({ style: e.target.value as LabStyle })} className={FIELD}>
            {(Object.keys(STYLE_PRESETS) as LabStyle[]).map((s) => (
              <option key={s} value={s}>{t(`backtestLab.styles.${s}`)}</option>
            ))}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          <span>{t("backtestLab.interval")}</span>
          <select value={values.interval} onChange={(e) => onChange({ interval: e.target.value })} className={FIELD}>
            {preset.intervals.map((iv) => <option key={iv} value={iv}>{iv}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-sm">
          <span>{t("backtestLab.strategy")}</span>
          <select
            value={values.strategyId}
            onChange={(e) => onChange({ strategyId: e.target.value })}
            disabled={!strategies?.length}
            className={FIELD}
          >
            {strategies ? null : <option value="">{t("backtestLab.loadingStrategies")}</option>}
            {strategies?.map((s) => <option key={s.id} value={s.id}>{s.id}</option>)}
          </select>
        </label>
        {amount("capital", t("backtestLab.capital"))}
        <label className="grid gap-1 text-sm">
          <span>{t("backtestLab.from")}</span>
          <input type="date" value={values.fromDate} onChange={(e) => onChange({ fromDate: e.target.value })} className={FIELD} />
        </label>
        <label className="grid gap-1 text-sm">
          <span>{t("backtestLab.to")}</span>
          <input type="date" value={values.toDate} onChange={(e) => onChange({ toDate: e.target.value })} className={FIELD} />
        </label>
        {amount("riskPct", t("backtestLab.riskPerTrade"))}
        {amount("maxOrderValue", t("backtestLab.maxOrderValue"))}
        {amount("maxDailyLoss", t("backtestLab.maxDailyLoss"))}
        <label className="grid content-start gap-1 text-sm">
          <span>{t("backtestLab.stopPrice")}</span>
          <select value={values.fillModel} onChange={(e) => onChange({ fillModel: e.target.value as SetupValues["fillModel"] })} className={FIELD}>
            <option value="simulated">{t("backtestLab.stopPrices.simulated")}</option>
            <option value="stress">{t("backtestLab.stopPrices.stress")}</option>
          </select>
        </label>
      </div>

      {strategy && strategy.params.length > 0 ? (
        <fieldset className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <legend className="mb-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">{t("backtestLab.parameters")}</legend>
          {strategy.params.map((p) => (
            <label key={p.name} className="grid gap-1 text-sm">
              <span>{p.name}</span>
              <input
                type="number"
                step={p.type === "int" ? 1 : "any"}
                value={values.params[p.name] ?? ""}
                onChange={(e) => onChange({ params: { ...values.params, [p.name]: e.target.value } })}
                className={FIELD}
              />
            </label>
          ))}
        </fieldset>
      ) : null}

      {strategiesError ? (
        <p role="alert" className="mt-3 text-sm text-danger">{t("backtestLab.strategiesFailed", { message: strategiesError })}</p>
      ) : null}

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <button
          type="submit"
          disabled={submitting || !strategy}
          className="inline-flex items-center gap-1.5 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50"
        >
          <Play className="h-4 w-4" aria-hidden="true" /> {submitting ? t("backtestLab.submitting") : t("backtestLab.run")}
        </button>
        <button type="button" onClick={onReset} className="inline-flex items-center gap-1.5 rounded-md border px-3 py-2 text-sm">
          <RotateCcw className="h-4 w-4" aria-hidden="true" /> {t("backtestLab.reset")}
        </button>
        {preset.squareOff ? (
          <span className="text-xs text-muted-foreground">{t("backtestLab.squareOff", { time: preset.squareOff })}</span>
        ) : null}
      </div>
    </form>
  );
}

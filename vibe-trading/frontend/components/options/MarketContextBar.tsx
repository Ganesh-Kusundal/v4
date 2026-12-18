import { useEffect, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

export type MarketSource = "live" | "core" | "manual";

interface Props {
  underlying: string;
  expiryDate: string;
  spot: number;
  expiryDays: number;
  source: MarketSource;
  manual: boolean;
  loading: boolean;
  error: string | null;
  onLoad: (underlying: string) => void;
  onExpiryChange: (expiryDate: string) => void;
  onSpotChange: (spot: number) => void;
  onExpiryDaysChange: (days: number) => void;
}

const INPUT_CLS =
  "rounded-md border border-border/60 bg-background px-2 py-1.5 text-sm tabular-nums outline-none focus:ring-2 focus:ring-primary/40 read-only:opacity-70";

export function MarketContextBar({
  underlying, expiryDate, spot, expiryDays, source, manual, loading, error,
  onLoad, onExpiryChange, onSpotChange, onExpiryDaysChange,
}: Props) {
  const { t } = useTranslation();
  const [underlyingInput, setUnderlyingInput] = useState(underlying);

  useEffect(() => { setUnderlyingInput(underlying); }, [underlying]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next = underlyingInput.trim().toUpperCase();
    if (next) onLoad(next);
  };

  return (
    <section aria-label={t("options.context.label")} className="flex flex-wrap items-end gap-3 rounded-xl border border-border/60 bg-card p-3 shadow-sm">
      <form onSubmit={submit} className="flex items-end gap-2">
        <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
          {t("options.context.underlying")}
          <input
            className={INPUT_CLS}
            value={underlyingInput}
            onChange={(event) => setUnderlyingInput(event.target.value)}
            aria-label={t("options.context.underlying")}
          />
        </label>
        <button type="submit" disabled={loading} className="rounded-md border px-3 py-1.5 text-sm disabled:opacity-50">
          {t("options.context.load")}
        </button>
      </form>
      <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
        {t("options.context.expiry")}
        <input
          type="date"
          className={INPUT_CLS}
          value={expiryDate}
          onChange={(event) => onExpiryChange(event.target.value)}
          aria-label={t("options.context.expiry")}
        />
      </label>
      <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
        {t("options.context.spot")}
        <input
          type="number"
          step="any"
          min={0}
          className={INPUT_CLS}
          value={Number.isFinite(spot) ? spot : ""}
          readOnly={!manual}
          onChange={(event) => onSpotChange(event.target.valueAsNumber)}
          aria-label={t("options.context.spot")}
        />
      </label>
      <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
        {t("options.context.daysToExpiry")}
        <input
          type="number"
          step={1}
          min={1}
          className={INPUT_CLS}
          value={Number.isFinite(expiryDays) ? expiryDays : ""}
          readOnly={!manual}
          onChange={(event) => onExpiryDaysChange(event.target.valueAsNumber)}
          aria-label={t("options.context.daysToExpiry")}
        />
      </label>
      <span className="rounded bg-muted px-2 py-1 text-xs text-muted-foreground">
        {t(`options.context.source.${source}`)}
      </span>
      {loading && <span role="status" className="text-xs text-muted-foreground">{t("options.context.loading")}</span>}
      {manual && <span className="text-xs text-muted-foreground">{t("options.context.manualHint")}</span>}
      {error && <span role="alert" className="text-xs text-danger">{error}</span>}
    </section>
  );
}

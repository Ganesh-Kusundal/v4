import { useTranslation } from "react-i18next";
import { istDate } from "@/hooks/useWorkspaceQuotes";
import type { LiveQuote } from "@/hooks/useLiveQuotes";
import type { StockFacts } from "@/lib/api";
import { formatInrCurrency, UNKNOWN_TEXT } from "../../../shared/format.ts";

export const formatChange = (percent: number | null | undefined): string =>
  percent == null ? UNKNOWN_TEXT : `${percent > 0 ? "+" : ""}${percent.toFixed(2)}%`;

export function StockHeader({ symbol, quote, facts }: { symbol: string; quote: LiveQuote | null; facts: StockFacts | null }) {
  const { t } = useTranslation();
  // An older day's change or volume must not pass for today's.
  const todays = facts?.last_date === istDate() ? facts : null;
  // The screener's change only fills in until a quote arrives.
  const change = quote ? quote.changePct : todays?.day_change_pct;
  const pace = todays?.pace_ratio;
  return (
    <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
      <h1 className="text-lg font-semibold">{symbol.replace(/^NSE:/, "")}</h1>
      <span className="text-lg tabular-nums">{formatInrCurrency(quote?.ltp)}</span>
      <span className="tabular-nums">{formatChange(change)}</span>
      <span className="text-sm">{t("workspace.pace", { ratio: pace == null ? UNKNOWN_TEXT : pace.toFixed(1) })}</span>
      <dl className="flex flex-wrap gap-x-4 text-sm">
        <div className="flex gap-1">
          <dt className="text-muted-foreground">{t("workspace.atr")}</dt>
          <dd className="tabular-nums">{formatInrCurrency(facts?.atr14)}</dd>
        </div>
        <div className="flex gap-1">
          <dt className="text-muted-foreground">{t("workspace.range52w")}</dt>
          <dd className="tabular-nums">
            {formatInrCurrency(facts?.low_52w)} – {formatInrCurrency(facts?.high_52w)}
          </dd>
        </div>
      </dl>
    </div>
  );
}

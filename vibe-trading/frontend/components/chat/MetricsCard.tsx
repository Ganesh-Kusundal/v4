import { memo } from "react";
import i18n from "@/i18n";
import { cn } from "@/lib/utils";
import { getMetricLabel, DISPLAY_ORDER, formatMetricVal, metricSentiment } from "@/lib/formatters";

const SENTIMENT = {
  positive: "text-success",
  neutral: "text-foreground",
  negative: "text-danger",
} as const;

// Verdict must never be color-only: metricSentiment is a threshold judgment
// (Sharpe +0.20 renders red, +1.50 green — identical glyphs otherwise), so a
// redundant shape + sr-only word carries it for color-blind and AT users.
const SENTIMENT_GLYPH: Partial<Record<string, string>> = { positive: "▲", negative: "▼" };
const SENTIMENT_SR_KEY: Partial<Record<string, string>> = { positive: "metrics.good", negative: "metrics.poor" };

interface Props {
  metrics: Record<string, number | null>;
  compact?: boolean;
  /** Show exactly these keys, in order, a null one as "—"; default DISPLAY_ORDER keys that have a value. */
  keys?: string[];
  /** Use the research lab's labels (its trip figures are gross of fees). */
  lab?: boolean;
}

export const MetricsCard = memo(function MetricsCard({ metrics, compact = false, keys, lab = false }: Props) {
  const entries = (keys ?? DISPLAY_ORDER.filter((k) => metrics[k] != null))
    .map((k) => ({ k, v: metrics[k] ?? null }));

  if (entries.length === 0) return null;

  const shown = compact ? entries.slice(0, 6) : entries;

  return (
    <div className={cn(
      "grid gap-1.5 rounded-xl border border-border/60 bg-muted/20 p-3",
      compact ? "grid-cols-3" : "grid-cols-[repeat(auto-fit,minmax(120px,1fr))]"
    )}>
      {shown.map(({ k, v }) => (
        <div
          key={k}
          className="text-center py-1"
          title={i18n.exists(`metrics.gloss.${k}`) ? i18n.t(`metrics.gloss.${k}` as never) : undefined}
        >
          <p className="text-[10px] text-muted-foreground uppercase tracking-wide font-medium">
            {getMetricLabel(k, lab)}
          </p>
          <p className={cn(
            "text-sm font-semibold font-mono tabular-nums mt-0.5",
            SENTIMENT[metricSentiment(k, v)]
          )}>
            {SENTIMENT_GLYPH[metricSentiment(k, v)] != null && (
              <span aria-hidden="true" className="me-0.5 text-[10px] align-middle">
                {SENTIMENT_GLYPH[metricSentiment(k, v)]}
              </span>
            )}
            {formatMetricVal(k, v)}
            {SENTIMENT_SR_KEY[metricSentiment(k, v)] != null && (
              <span className="sr-only"> {i18n.t(SENTIMENT_SR_KEY[metricSentiment(k, v)]! as never)}</span>
            )}
          </p>
        </div>
      ))}
    </div>
  );
});

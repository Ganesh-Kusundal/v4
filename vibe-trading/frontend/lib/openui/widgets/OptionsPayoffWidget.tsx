import { defineComponent } from "@openuidev/react-lang";
import { z } from "zod/v4";
import { OptionsPayoffChart } from "@/components/charts/OptionsPayoffChart";
import { cn } from "@/lib/utils";
import { WidgetShell } from "./WidgetShell";
import { useOptionsPayoff } from "./optionsPayoffCache";

const optionLegSchema = z.object({
  option_type: z.enum(["call", "put"]),
  strike: z.number(),
  qty: z.number(),
  premium: z.number().optional(),
});

const optionsPayoffProps = z.object({
  underlying: z.string(),
  spot: z.number(),
  expiryDays: z.number(),
  legs: z.array(optionLegSchema),
  spotShiftPct: z.number().optional(),
  ivShiftPct: z.number().optional(),
  height: z.number().optional(),
});

function formatMoney(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function SummaryPill({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: string;
  tone?: "positive" | "negative" | "neutral";
}) {
  return (
    <div className="inline-flex items-center gap-1.5 rounded-md border border-border/60 bg-muted/30 px-2.5 py-1 text-xs">
      <span className="text-muted-foreground">{label}</span>
      <span
        className={cn(
          "font-semibold tabular-nums",
          tone === "positive" && "text-success",
          tone === "negative" && "text-danger",
          tone === "neutral" && "text-foreground",
        )}
      >
        {value}
      </span>
    </div>
  );
}

export const OptionsPayoffWidget = defineComponent({
  name: "OptionsPayoffWidget",
  props: optionsPayoffProps,
  description:
    "Interactive Black-Scholes options strategy expiry payoff diagram with max profit, max loss, breakevens, and entry cost summary.",
  component: ({ props, bindSource }) => {
    const rawHeight = Number(props.height);
    const height = Number.isFinite(rawHeight)
      ? Math.max(180, Math.min(640, Math.round(rawHeight)))
      : 320;

    const {
      data,
      loading,
      error,
      unavailableReason,
      underlying,
      effectiveSpot,
      expiryDays,
      volatility,
      legs,
    } = useOptionsPayoff({
      underlying: props.underlying,
      spot: props.spot,
      expiryDays: props.expiryDays,
      legs: props.legs,
      spotShiftPct: props.spotShiftPct ?? 0,
      ivShiftPct: props.ivShiftPct ?? 0,
    });

    const subtitle =
      effectiveSpot > 0
        ? `Spot ${effectiveSpot.toLocaleString(undefined, { maximumFractionDigits: 2 })} · ${expiryDays}d · IV ${(volatility * 100).toFixed(1)}% · ${legs.length} leg${legs.length === 1 ? "" : "s"}`
        : `${legs.length} leg${legs.length === 1 ? "" : "s"}`;

    const summary = data?.summary;
    const maxProfitText = summary
      ? summary.profit_unbounded || summary.max_profit === null
        ? "Unlimited"
        : formatMoney(summary.max_profit)
      : "—";
    const maxLossText = summary
      ? summary.loss_unbounded || summary.max_loss === null
        ? "Unlimited"
        : formatMoney(summary.max_loss)
      : "—";
    const entryCostText = summary
      ? summary.entry_side === "flat"
        ? formatMoney(summary.entry_cost)
        : `${formatMoney(summary.entry_cost)} (${summary.entry_side})`
      : "—";

    const maxProfitTone =
      summary && (summary.profit_unbounded || (summary.max_profit ?? 0) > 0) ? "positive" : "neutral";
    const maxLossTone =
      summary && (summary.loss_unbounded || (summary.max_loss ?? 0) < 0) ? "negative" : "neutral";

    return (
      <WidgetShell
        title={`${underlying} Payoff`}
        subtitle={subtitle}
        source={unavailableReason || error ? "unavailable" : "Black-Scholes"}
        loading={loading}
        error={error}
        unavailableReason={unavailableReason}
        sourceBinding={bindSource?.()}
      >
        {data ? (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <SummaryPill label="Max Profit" value={maxProfitText} tone={maxProfitTone} />
              <SummaryPill label="Max Loss" value={maxLossText} tone={maxLossTone} />
              <SummaryPill label="Entry Cost" value={entryCostText} />
            </div>
            <OptionsPayoffChart
              curve={data.expiry_curve}
              entrySpot={effectiveSpot}
              breakevens={Array.isArray(data.summary.breakevens) ? data.summary.breakevens : []}
              height={height}
            />
          </div>
        ) : null}
      </WidgetShell>
    );
  },
});

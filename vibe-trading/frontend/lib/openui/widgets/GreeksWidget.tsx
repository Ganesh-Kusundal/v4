import { defineComponent } from "@openuidev/react-lang";
import { z } from "zod/v4";
import { GreeksCards } from "@/components/options/GreeksCards";
import { WidgetShell } from "./WidgetShell";
import { useOptionsPayoff } from "./optionsPayoffCache";

const optionLegSchema = z.object({
  option_type: z.enum(["call", "put"]),
  strike: z.number(),
  qty: z.number(),
  premium: z.number().optional(),
});

const greeksWidgetProps = z.object({
  underlying: z.string(),
  spot: z.number(),
  expiryDays: z.number(),
  legs: z.array(optionLegSchema),
  spotShiftPct: z.number().optional(),
  ivShiftPct: z.number().optional(),
});

export const GreeksWidget = defineComponent({
  name: "GreeksWidget",
  props: greeksWidgetProps,
  description:
    "Black-Scholes portfolio Greeks cards (Delta, Gamma, Theta, Vega, Rho) for a multi-leg options strategy.",
  component: ({ props, bindSource }) => {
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

    return (
      <WidgetShell
        title={`${underlying} Greeks`}
        subtitle={subtitle}
        source={unavailableReason || error ? "unavailable" : "Black-Scholes"}
        loading={loading}
        error={error}
        unavailableReason={unavailableReason}
        sourceBinding={bindSource?.()}
      >
        {data ? <GreeksCards greeks={data.greeks} /> : null}
      </WidgetShell>
    );
  },
});

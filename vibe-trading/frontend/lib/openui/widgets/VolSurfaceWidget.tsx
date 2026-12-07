import { useEffect, useMemo, useState } from "react";
import { defineComponent } from "@openuidev/react-lang";
import { z } from "zod/v4";
import { api } from "@/lib/api";
import type {
  OptionsChainData,
  VolatilityObservation,
  VolatilitySurfacePoint,
  VolatilitySurfaceResponse,
} from "@/lib/options";
import { cn } from "@/lib/utils";
import { WidgetShell } from "./WidgetShell";

const volObservationSchema = z.object({
  strike: z.number(),
  time_to_expiry: z.number(),
  implied_volatility: z.number(),
});

const volSurfaceProps = z.object({
  ticker: z.string(),
  spot: z.number(),
  expiries: z.array(z.number()).optional(),
  observations: z.array(volObservationSchema).optional(),
});

function sanitizeObservations(raw: unknown): VolatilityObservation[] {
  if (!Array.isArray(raw)) return [];
  const deduped = new Map<string, { strike: number; time_to_expiry: number; ivSum: number; count: number }>();

  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const entry = item as Record<string, unknown>;
    const strike = Number(entry.strike);
    const tte = Number(entry.time_to_expiry);
    const iv = Number(entry.implied_volatility);
    if (!Number.isFinite(strike) || strike <= 0) continue;
    if (!Number.isFinite(tte) || tte <= 0) continue;
    if (!Number.isFinite(iv) || iv < 0) continue;

    const key = `${strike.toFixed(4)}:${tte.toFixed(6)}`;
    const existing = deduped.get(key);
    if (existing) {
      existing.ivSum += iv;
      existing.count += 1;
    } else {
      deduped.set(key, { strike, time_to_expiry: tte, ivSum: iv, count: 1 });
    }
  }

  return Array.from(deduped.values()).map((entry) => ({
    strike: entry.strike,
    time_to_expiry: entry.time_to_expiry,
    implied_volatility: entry.ivSum / entry.count,
  }));
}

function buildChainObservations(chain: OptionsChainData): VolatilityObservation[] {
  const nowSec = Date.now() / 1000;
  const fallbackExp = Number.isFinite(chain.expiration) && chain.expiration > 0 ? chain.expiration : nowSec + 30 * 86400;
  const grouped = new Map<string, { strike: number; time_to_expiry: number; ivSum: number; count: number }>();

  for (const row of [...chain.calls, ...chain.puts]) {
    if (
      row.implied_volatility === null ||
      !Number.isFinite(row.implied_volatility) ||
      row.implied_volatility <= 0
    ) {
      continue;
    }
    if (!Number.isFinite(row.strike) || row.strike <= 0) continue;

    const expSec =
      Number.isFinite(row.expiration) && row.expiration > 0 ? row.expiration : fallbackExp;
    const tte = Math.max(1 / 365, Number(((expSec - nowSec) / (365 * 86400)).toFixed(6)));
    const key = `${row.strike.toFixed(4)}:${tte.toFixed(6)}`;
    const existing = grouped.get(key);
    if (existing) {
      existing.ivSum += row.implied_volatility;
      existing.count += 1;
    } else {
      grouped.set(key, { strike: row.strike, time_to_expiry: tte, ivSum: row.implied_volatility, count: 1 });
    }
  }

  return Array.from(grouped.values()).map((entry) => ({
    strike: entry.strike,
    time_to_expiry: entry.time_to_expiry,
    implied_volatility: entry.ivSum / entry.count,
  }));
}

function selectCompactStrikes(observations: VolatilityObservation[], spot: number, maxStrikes = 9): number[] {
  const unique = Array.from(new Set(observations.map((o) => o.strike))).sort((a, b) => a - b);
  if (unique.length <= maxStrikes) return unique;
  return [...unique]
    .sort((a, b) => Math.abs(a - spot) - Math.abs(b - spot))
    .slice(0, maxStrikes)
    .sort((a, b) => a - b);
}

function pointKey(strike: number, expiry: number): string {
  return `${strike.toFixed(4)}:${expiry.toFixed(6)}`;
}

export const VolSurfaceWidget = defineComponent({
  name: "VolSurfaceWidget",
  props: volSurfaceProps,
  description:
    "Implied volatility surface matrix (strikes by expiries) computed from provided IV observations or fetched from the live options chain.",
  component: ({ props, bindSource }) => {
    const ticker = typeof props.ticker === "string" ? props.ticker.trim().toUpperCase() : "";
    const rawSpot = Number(props.spot);
    const inputSpot = Number.isFinite(rawSpot) && rawSpot > 0 ? rawSpot : 0;

    const providedObservations = useMemo(
      () => sanitizeObservations(props.observations),
      [props.observations],
    );
    const validExpiries = useMemo(() => {
      if (!Array.isArray(props.expiries)) return undefined;
      const filtered = props.expiries
        .map(Number)
        .filter((v) => Number.isFinite(v) && v > 0);
      return filtered.length > 0 ? Array.from(new Set(filtered)).sort((a, b) => a - b) : undefined;
    }, [props.expiries]);

    const requestKey = useMemo(
      () =>
        JSON.stringify({
          ticker,
          spot: inputSpot,
          expiries: validExpiries ?? null,
          observations: providedObservations,
        }),
      [ticker, inputSpot, validExpiries, providedObservations],
    );

    const [state, setState] = useState<{
      key: string;
      surface: VolatilitySurfaceResponse | null;
      spotUsed: number;
      source: string | null;
      unavailableReason: string | null;
    }>({
      key: "",
      surface: null,
      spotUsed: 0,
      source: null,
      unavailableReason: null,
    });

    const missingInputsReason =
      providedObservations.length > 0
        ? inputSpot <= 0
          ? "Underlying spot price must be greater than zero."
          : null
        : !ticker
          ? "Ticker symbol is required when volatility observations are omitted."
          : null;

    useEffect(() => {
      if (missingInputsReason) return;
      const controller = new AbortController();
      let cancelled = false;

      const run = async () => {
        try {
          if (providedObservations.length > 0) {
            const strikes = selectCompactStrikes(providedObservations, inputSpot);
            const surface = await api.computeVolatilitySurface(
              {
                observations: providedObservations,
                spot: inputSpot,
                strikes,
                ...(validExpiries ? { expiries: validExpiries } : {}),
              },
              controller.signal,
            );
            if (cancelled) return;
            setState({
              key: requestKey,
              surface,
              spotUsed: inputSpot,
              source: "Observed IV",
              unavailableReason: null,
            });
            return;
          }

          const chainRes = await api.getOptionsChain(ticker, undefined, 12);
          if (cancelled || controller.signal.aborted) return;

          if (!chainRes.ok || !chainRes.data) {
            setState({
              key: requestKey,
              surface: null,
              spotUsed: 0,
              source: "unavailable",
              unavailableReason: chainRes.error || `Options chain unavailable for ${ticker}.`,
            });
            return;
          }

          const chainSpot =
            chainRes.data.underlying_price != null &&
            Number.isFinite(chainRes.data.underlying_price) &&
            chainRes.data.underlying_price > 0
              ? chainRes.data.underlying_price
              : 0;
          const spotUsed = inputSpot > 0 ? inputSpot : chainSpot;
          if (spotUsed <= 0) {
            setState({
              key: requestKey,
              surface: null,
              spotUsed: 0,
              source: "unavailable",
              unavailableReason: `Spot price unavailable for ${ticker}.`,
            });
            return;
          }

          const chainObs = buildChainObservations(chainRes.data);
          if (chainObs.length < 2) {
            setState({
              key: requestKey,
              surface: null,
              spotUsed,
              source: "unavailable",
              unavailableReason: `Insufficient implied volatility points in ${ticker} options chain.`,
            });
            return;
          }

          const strikes = selectCompactStrikes(chainObs, spotUsed);
          const surface = await api.computeVolatilitySurface(
            {
              observations: chainObs,
              spot: spotUsed,
              strikes,
              ...(validExpiries ? { expiries: validExpiries } : {}),
            },
            controller.signal,
          );
          if (cancelled || controller.signal.aborted) return;

          setState({
            key: requestKey,
            surface,
            spotUsed,
            source: chainRes.source || "Options Chain",
            unavailableReason: null,
          });
        } catch (err: unknown) {
          if (cancelled || controller.signal.aborted) return;
          const message =
            err instanceof Error && err.message
              ? err.message
              : "Failed to compute volatility surface.";
          setState({
            key: requestKey,
            surface: null,
            spotUsed: inputSpot,
            source: "unavailable",
            unavailableReason: message,
          });
        }
      };

      void run();

      return () => {
        cancelled = true;
        controller.abort();
      };
    }, [missingInputsReason, requestKey, ticker, inputSpot, providedObservations, validExpiries]);

    const settled = state.key === requestKey;
    const loading = !missingInputsReason && !settled;
    const surface = settled ? state.surface : null;
    const unavailableReason = missingInputsReason ?? (settled ? state.unavailableReason : null);
    const source = missingInputsReason ? "unavailable" : settled ? state.source : null;

    const { pointMap, minIv, maxIv } = useMemo(() => {
      const map = new Map<string, VolatilitySurfacePoint>();
      let min = Infinity;
      let max = -Infinity;
      for (const pt of surface?.points ?? []) {
        map.set(pointKey(pt.strike, pt.time_to_expiry), pt);
        if (Number.isFinite(pt.implied_volatility)) {
          min = Math.min(min, pt.implied_volatility);
          max = Math.max(max, pt.implied_volatility);
        }
      }
      return {
        pointMap: map,
        minIv: Number.isFinite(min) ? min : 0,
        maxIv: Number.isFinite(max) ? max : 0,
      };
    }, [surface]);

    const cellStyle = (iv: number) => {
      const ratio = maxIv === minIv ? 0.5 : (iv - minIv) / (maxIv - minIv);
      return {
        backgroundColor: `rgba(37, 99, 235, ${0.10 + ratio * 0.68})`,
        color: ratio > 0.62 ? "#ffffff" : undefined,
      };
    };

    const subtitle = surface
      ? `Spot ${(settled ? state.spotUsed : inputSpot).toLocaleString(undefined, { maximumFractionDigits: 2 })} · ${surface.strikes.length} strikes × ${surface.expiries.length} expir${surface.expiries.length === 1 ? "y" : "ies"}`
      : undefined;

    return (
      <WidgetShell
        title={`${ticker || "IV"} Volatility Surface`}
        subtitle={subtitle}
        source={source}
        loading={loading}
        unavailableReason={unavailableReason}
        sourceBinding={bindSource?.()}
      >
        {surface ? (
          <div className="overflow-x-auto">
            <table className="w-full border-separate border-spacing-1 text-center text-xs">
              <thead>
                <tr className="text-[11px] text-muted-foreground">
                  <th className="px-2 py-1 text-left font-medium">Strike</th>
                  {surface.expiries.map((exp) => (
                    <th key={exp} className="px-2 py-1 font-medium whitespace-nowrap">
                      {Math.max(1, Math.round(exp * 365))}d
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {surface.strikes.map((strike) => (
                  <tr key={strike}>
                    <th className="px-2 py-1.5 text-left font-medium tabular-nums text-foreground whitespace-nowrap">
                      {strike.toLocaleString(undefined, { maximumFractionDigits: 2 })}
                    </th>
                    {surface.expiries.map((exp) => {
                      const pt = pointMap.get(pointKey(strike, exp));
                      if (!pt || !Number.isFinite(pt.implied_volatility)) {
                        return (
                          <td key={exp} className="rounded bg-muted/30 px-2 py-1.5 text-muted-foreground">
                            —
                          </td>
                        );
                      }
                      return (
                        <td
                          key={exp}
                          style={cellStyle(pt.implied_volatility)}
                          className={cn(
                            "rounded px-2 py-1.5 font-medium tabular-nums whitespace-nowrap",
                            pt.source === "observed" && "ring-1 ring-inset ring-primary/40",
                          )}
                          title={`${pt.source === "observed" ? "Observed" : "Interpolated"} IV`}
                        >
                          {(pt.implied_volatility * 100).toFixed(1)}%
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </WidgetShell>
    );
  },
});

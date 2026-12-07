import { useEffect, useMemo, useState } from "react";
import { defineComponent } from "@openuidev/react-lang";
import { z } from "zod/v4";
import { api } from "@/lib/api";
import {
  bidAskSpreadPct,
  expirationLabel,
  type OptionsChainData,
  type OptionsContractRow,
} from "@/lib/options";
import { cn } from "@/lib/utils";
import { WidgetShell } from "./WidgetShell";

const optionsChainProps = z.object({
  ticker: z.string(),
  expiry: z.number().optional(),
  strikeWindow: z.number().optional(),
});

function fmtPrice(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function fmtOi(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const rounded = Math.round(value);
  if (rounded >= 1_000_000) return `${(rounded / 1_000_000).toFixed(1)}M`;
  if (rounded >= 1_000) return `${(rounded / 1_000).toFixed(1)}K`;
  return rounded.toLocaleString();
}

function fmtIv(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return `${(value * 100).toFixed(1)}%`;
}

export const OptionsChainWidget = defineComponent({
  name: "OptionsChainWidget",
  props: optionsChainProps,
  description:
    "Compact ATM-centered options chain table displaying Call and Put LTP, Open Interest, and Implied Volatility by strike.",
  component: ({ props, bindSource }) => {
    const ticker = typeof props.ticker === "string" ? props.ticker.trim().toUpperCase() : "";
    const rawExpiry = props.expiry !== undefined ? Number(props.expiry) : NaN;
    const expiry = Number.isFinite(rawExpiry) && rawExpiry > 0 ? rawExpiry : undefined;
    const rawWindow = Number(props.strikeWindow);
    const strikeWindow = Number.isFinite(rawWindow)
      ? Math.max(1, Math.min(30, Math.round(rawWindow)))
      : 8;

    const [state, setState] = useState<{
      key: string;
      data: OptionsChainData | null;
      source: string | null;
      unavailableReason: string | null;
    }>({
      key: "",
      data: null,
      source: null,
      unavailableReason: null,
    });

    const requestKey = `${ticker}:${expiry ?? ""}:${strikeWindow}`;

    useEffect(() => {
      if (!ticker) return;
      let cancelled = false;

      void api
        .getOptionsChain(ticker, expiry, strikeWindow)
        .then((res) => {
          if (cancelled) return;
          if (!res.ok || !res.data) {
            setState({
              key: requestKey,
              data: null,
              source: "unavailable",
              unavailableReason: res.error || `Options chain unavailable for ${ticker}.`,
            });
            return;
          }
          if (res.data.calls.length === 0 && res.data.puts.length === 0) {
            setState({
              key: requestKey,
              data: null,
              source: "unavailable",
              unavailableReason: `No option contracts returned for ${ticker}.`,
            });
            return;
          }
          setState({
            key: requestKey,
            data: res.data,
            source: res.source || null,
            unavailableReason: null,
          });
        })
        .catch((err: unknown) => {
          if (cancelled) return;
          const message =
            err instanceof Error && err.message
              ? err.message
              : `Options chain unavailable for ${ticker}.`;
          setState({
            key: requestKey,
            data: null,
            source: "unavailable",
            unavailableReason: message,
          });
        });

      return () => {
        cancelled = true;
      };
    }, [requestKey, ticker, expiry, strikeWindow]);

    const settled = state.key === requestKey;
    const loading = Boolean(ticker && !settled);
    const data = settled ? state.data : null;
    const unavailableReason = !ticker
      ? "Ticker symbol is required."
      : settled
        ? state.unavailableReason
        : null;
    const source = !ticker ? "unavailable" : settled ? state.source : null;

    const { rows, atmStrike } = useMemo(() => {
      if (!data) return { rows: [] as Array<{ strike: number; call?: OptionsContractRow; put?: OptionsContractRow }>, atmStrike: null as number | null };

      const callsByStrike = new Map<number, OptionsContractRow>();
      for (const c of data.calls) {
        if (Number.isFinite(c.strike)) callsByStrike.set(c.strike, c);
      }
      const putsByStrike = new Map<number, OptionsContractRow>();
      for (const p of data.puts) {
        if (Number.isFinite(p.strike)) putsByStrike.set(p.strike, p);
      }

      const allStrikes = Array.from(
        new Set([...callsByStrike.keys(), ...putsByStrike.keys()]),
      ).sort((a, b) => a - b);

      const atm =
        data.atm_strike != null && Number.isFinite(data.atm_strike) && data.atm_strike > 0
          ? data.atm_strike
          : data.underlying_price != null && Number.isFinite(data.underlying_price) && data.underlying_price > 0
            ? data.underlying_price
            : null;

      let selectedStrikes = allStrikes;
      const maxRows = Math.max(strikeWindow, 3);
      if (atm !== null && allStrikes.length > maxRows) {
        selectedStrikes = [...allStrikes]
          .sort((a, b) => Math.abs(a - atm) - Math.abs(b - atm))
          .slice(0, maxRows)
          .sort((a, b) => a - b);
      }

      return {
        atmStrike: data.atm_strike != null && Number.isFinite(data.atm_strike) ? data.atm_strike : null,
        rows: selectedStrikes.map((strike) => ({
          strike,
          call: callsByStrike.get(strike),
          put: putsByStrike.get(strike),
        })),
      };
    }, [data, strikeWindow]);

    const subtitle = data
      ? [
          data.underlying_price != null && Number.isFinite(data.underlying_price)
            ? `Spot ${fmtPrice(data.underlying_price)}`
            : null,
          Number.isFinite(data.expiration) && data.expiration > 0
            ? `Exp ${expirationLabel(data.expiration)}`
            : null,
          `${rows.length} strikes`,
        ]
          .filter(Boolean)
          .join(" · ")
      : undefined;

    return (
      <WidgetShell
        title={`${ticker || "Options"} Chain`}
        subtitle={subtitle}
        source={source}
        loading={loading}
        unavailableReason={unavailableReason}
        sourceBinding={bindSource?.()}
      >
        {data ? (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-border/60 text-[10px] uppercase tracking-wide text-muted-foreground">
                  <th colSpan={3} className="pb-1 text-center font-semibold text-success">
                    Calls
                  </th>
                  <th className="pb-1 text-center font-semibold text-foreground" />
                  <th colSpan={3} className="pb-1 text-center font-semibold text-danger">
                    Puts
                  </th>
                </tr>
                <tr className="border-b border-border/60 text-[11px] text-muted-foreground">
                  <th className="py-1.5 pe-2 text-end font-medium">IV</th>
                  <th className="py-1.5 pe-2 text-end font-medium">OI</th>
                  <th className="py-1.5 pe-2 text-end font-medium">LTP</th>
                  <th className="py-1.5 px-2.5 text-center font-semibold text-foreground">Strike</th>
                  <th className="py-1.5 ps-2 text-end font-medium">LTP</th>
                  <th className="py-1.5 ps-2 text-end font-medium">OI</th>
                  <th className="py-1.5 ps-2 text-end font-medium">IV</th>
                </tr>
              </thead>
              <tbody>
                {rows.map(({ strike, call, put }) => {
                  const isAtm = atmStrike !== null && strike === atmStrike;
                  const callSpread = call ? bidAskSpreadPct(call.bid, call.ask) : null;
                  const putSpread = put ? bidAskSpreadPct(put.bid, put.ask) : null;

                  return (
                    <tr
                      key={strike}
                      className={cn(
                        "border-b border-border/30 transition-colors",
                        isAtm ? "bg-primary/10 font-medium" : "hover:bg-muted/40",
                      )}
                    >
                      <td className="py-1.5 pe-2 text-end tabular-nums text-muted-foreground">
                        {fmtIv(call?.implied_volatility)}
                      </td>
                      <td className="py-1.5 pe-2 text-end tabular-nums text-muted-foreground">
                        {fmtOi(call?.open_interest)}
                      </td>
                      <td
                        className="py-1.5 pe-2 text-end tabular-nums"
                        title={callSpread !== null ? `Spread ${callSpread.toFixed(2)}%` : undefined}
                      >
                        {fmtPrice(call?.last_price)}
                      </td>
                      <td className="bg-muted/30 py-1.5 px-2.5 text-center font-semibold tabular-nums whitespace-nowrap">
                        {strike.toLocaleString(undefined, { maximumFractionDigits: 2 })}
                        {isAtm ? (
                          <span className="ms-1 rounded bg-primary/20 px-1 py-0.5 text-[9px] font-semibold text-primary">
                            ATM
                          </span>
                        ) : null}
                      </td>
                      <td
                        className="py-1.5 ps-2 text-end tabular-nums"
                        title={putSpread !== null ? `Spread ${putSpread.toFixed(2)}%` : undefined}
                      >
                        {fmtPrice(put?.last_price)}
                      </td>
                      <td className="py-1.5 ps-2 text-end tabular-nums text-muted-foreground">
                        {fmtOi(put?.open_interest)}
                      </td>
                      <td className="py-1.5 ps-2 text-end tabular-nums text-muted-foreground">
                        {fmtIv(put?.implied_volatility)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : null}
      </WidgetShell>
    );
  },
});

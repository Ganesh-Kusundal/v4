import { useEffect, useState } from "react";
import { defineComponent, type SourceBinding } from "@openuidev/react-lang";
import { z } from "zod/v4";
import { CandlestickChart } from "@/components/charts/CandlestickChart";
import type { PriceBar } from "@/lib/api";
import { authHeaders } from "@/lib/apiAuth";
import { UNAVAILABLE_SOURCE } from "../../../../shared/format.ts";
import { WidgetShell } from "./WidgetShell";

const VALID_RANGES = ["1M", "3M", "6M", "1Y", "ALL"] as const;
const VALID_INTERVALS = ["1d", "15m", "5m"] as const;

type CandleRange = (typeof VALID_RANGES)[number];
type CandleInterval = (typeof VALID_INTERVALS)[number];

const CandlestickWidgetPropsSchema = z.object({
  symbol: z.string(),
  range: z.enum(VALID_RANGES).optional(),
  interval: z.enum(VALID_INTERVALS).optional(),
  height: z.number().optional(),
});

function coerceString(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return "";
}

function coerceEnum<T extends string>(
  value: unknown,
  allowed: readonly T[],
  fallback: T,
): T {
  if (typeof value === "string") {
    const normalized = value.trim();
    if ((allowed as readonly string[]).includes(normalized)) {
      return normalized as T;
    }
  }
  return fallback;
}

function coerceHeight(value: unknown, fallback = 400): number {
  const num = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  if (!Number.isFinite(num)) return fallback;
  return Math.min(600, Math.max(260, Math.round(num)));
}

function mapBars(rawList: unknown): PriceBar[] {
  if (!Array.isArray(rawList)) return [];
  const bars: PriceBar[] = [];
  for (const item of rawList) {
    if (!item || typeof item !== "object") continue;
    const row = item as Record<string, unknown>;
    const timeRaw = row.time ?? row.date ?? row.timestamp;
    const time = typeof timeRaw === "string" ? timeRaw.trim() : "";
    const open = Number(row.open);
    const high = Number(row.high);
    const low = Number(row.low);
    const close = Number(row.close);
    const volumeNum = Number(row.volume);
    if (
      !time ||
      !Number.isFinite(open) ||
      !Number.isFinite(high) ||
      !Number.isFinite(low) ||
      !Number.isFinite(close)
    ) {
      continue;
    }
    bars.push({
      time,
      timestamp: typeof row.timestamp === "string" ? row.timestamp : undefined,
      code: typeof row.code === "string" ? row.code : undefined,
      open,
      high,
      low,
      close,
      volume: Number.isFinite(volumeNum) ? volumeNum : 0,
    });
  }
  return bars;
}

interface CandleState {
  loading: boolean;
  bars: PriceBar[];
  source: string | null;
  error: string | null;
  unavailableReason: string | null;
}

function CandlestickWidgetView({
  symbol: rawSymbol,
  range: rawRange,
  interval: rawInterval,
  height: rawHeight,
  sourceBinding,
}: {
  symbol: unknown;
  range: unknown;
  interval: unknown;
  height: unknown;
  sourceBinding?: SourceBinding;
}) {
  const symbol = coerceString(rawSymbol);
  const range: CandleRange = coerceEnum(rawRange, VALID_RANGES, "6M");
  const interval: CandleInterval = coerceEnum(rawInterval, VALID_INTERVALS, "1d");
  const height = coerceHeight(rawHeight, 400);

  const [state, setState] = useState<CandleState>({
    loading: Boolean(symbol),
    bars: [],
    source: null,
    error: null,
    unavailableReason: symbol ? null : "Symbol is required.",
  });

  useEffect(() => {
    if (!symbol) {
      setState({
        loading: false,
        bars: [],
        source: UNAVAILABLE_SOURCE,
        error: null,
        unavailableReason: "Symbol is required.",
      });
      return;
    }

    const controller = new AbortController();
    setState((prev) => ({
      ...prev,
      loading: true,
      error: null,
      unavailableReason: null,
    }));

    const params = new URLSearchParams({ symbol, range, interval });
    fetch(`/api/market/candles?${params.toString()}`, {
      headers: authHeaders(),
      signal: controller.signal,
    })
      .then(async (res) => {
        let body: Record<string, unknown> | null = null;
        try {
          const parsed: unknown = await res.json();
          if (parsed && typeof parsed === "object") {
            body = parsed as Record<string, unknown>;
          }
        } catch {
          // Ignore non-JSON error bodies and fall back to status code.
        }

        if (!res.ok) {
          const detail =
            (typeof body?.detail === "string" && body.detail) ||
            (typeof body?.message === "string" && body.message) ||
            (typeof body?.error === "string" && body.error) ||
            `HTTP ${res.status}`;
          throw new Error(detail);
        }

        const source = typeof body?.source === "string" ? body.source : null;
        const bars = mapBars(body?.bars ?? body?.candles ?? body?.data);
        const bodyReason =
          (typeof body?.reason === "string" && body.reason) ||
          (typeof body?.error === "string" && body.error) ||
          null;

        if (source === UNAVAILABLE_SOURCE || bars.length === 0) {
          setState({
            loading: false,
            bars: [],
            source: source ?? UNAVAILABLE_SOURCE,
            error: null,
            unavailableReason: bodyReason ?? `No candle data available for ${symbol}.`,
          });
          return;
        }

        setState({
          loading: false,
          bars,
          source,
          error: null,
          unavailableReason: null,
        });
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setState({
          loading: false,
          bars: [],
          source: UNAVAILABLE_SOURCE,
          error: err instanceof Error ? err.message : "Failed to load market candles.",
          unavailableReason: null,
        });
      });

    return () => {
      controller.abort();
    };
  }, [symbol, range, interval]);

  return (
    <WidgetShell
      title={symbol ? `${symbol} Price Chart` : "Candlestick Chart"}
      subtitle={`${range} · ${interval}`}
      source={state.source}
      loading={state.loading}
      error={state.error}
      unavailableReason={state.unavailableReason}
      sourceBinding={sourceBinding}
    >
      <CandlestickChart data={state.bars} height={height} />
    </WidgetShell>
  );
}

export const CandlestickWidget = defineComponent({
  name: "CandlestickWidget",
  props: CandlestickWidgetPropsSchema,
  description:
    "Interactive OHLCV candlestick chart for an equity, index, or commodity symbol with range and interval controls.",
  component: ({ props, bindSource }) => (
    <CandlestickWidgetView
      symbol={props?.symbol}
      range={props?.range}
      interval={props?.interval}
      height={props?.height}
      sourceBinding={bindSource?.()}
    />
  ),
});

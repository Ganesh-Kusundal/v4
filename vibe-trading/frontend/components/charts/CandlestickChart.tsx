import { useEffect, useRef, useState, useMemo, useCallback } from "react";
import i18n from "@/i18n";
import { cn } from "@/lib/utils";
import { ChevronDown, RotateCcw } from "lucide-react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  LineSeries,
  TickMarkType,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import type { PriceBar, TradeMarker, IndicatorPoint } from "@/lib/api";
import { getChartTheme } from "@/lib/chart-theme";
import { abbreviateNum } from "@/lib/formatters";
import { useThemeDark } from "@/lib/theme-store";

type Sub = "vol" | "macd" | "rsi" | "kdj";
type Range = "1M" | "3M" | "6M" | "1Y" | "ALL";
type Overlay = "ma5" | "ma10" | "ma20" | "ma60" | "ema12" | "ema26" | "boll";

const OVERLAY_OPTIONS: { id: Overlay; label: string; group: string }[] = [
  { id: "ma5", label: "MA5", group: "MA" },
  { id: "ma10", label: "MA10", group: "MA" },
  { id: "ma20", label: "MA20", group: "MA" },
  { id: "ma60", label: "MA60", group: "MA" },
  { id: "ema12", label: "EMA12", group: "MA" },
  { id: "ema26", label: "EMA26", group: "MA" },
  { id: "boll", label: "BOLL", group: "Channel" },
];

const RANGE_BARS: Record<Range, number> = { "1M": 22, "3M": 63, "6M": 126, "1Y": 252, ALL: Infinity };
const OVERLAY_COLORS: Record<string, string> = {
  ma5: "#f59e0b",
  ma10: "#8b5cf6",
  ma20: "#3b82f6",
  ma60: "#ec4899",
  ema12: "#10b981",
  ema26: "#f97316",
  boll: "#6366f1",
};
const EXTRA_COLORS = ["#f59e0b", "#8b5cf6", "#3b82f6", "#ec4899", "#10b981", "#f97316", "#6366f1"];
const IST_TZ = "Asia/Kolkata";
const PURE_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const EPOCH_RE = /^\d{9,14}(?:\.\d+)?$/;

function parseTimestampMs(raw: string): number | null {
  const s = raw.trim();
  if (!s || PURE_DATE_RE.test(s)) return null;
  if (EPOCH_RE.test(s)) {
    const n = Number(s);
    if (!Number.isFinite(n)) return null;
    return n < 1e12 ? n * 1000 : n;
  }
  const parsed = Date.parse(s);
  return Number.isFinite(parsed) ? parsed : null;
}

export function formatChartTimestamp(raw: string, includeTime = true): string {
  const ms = parseTimestampMs(String(raw));
  if (ms === null) return raw;
  const fmt = new Intl.DateTimeFormat("en-IN", {
    timeZone: IST_TZ,
    day: "2-digit",
    month: "short",
    year: "numeric",
    ...(includeTime ? { hour: "2-digit", minute: "2-digit", hour12: false } : {}),
  });
  return includeTime ? `${fmt.format(ms)} IST` : fmt.format(ms);
}

function toChartTime(raw: string): { time: Time; sortKey: number } | null {
  const s = String(raw ?? "").trim();
  if (!s) return null;
  if (PURE_DATE_RE.test(s)) {
    const ms = Date.parse(`${s}T00:00:00Z`);
    return Number.isFinite(ms) ? { time: s as Time, sortKey: ms } : null;
  }
  const ms = parseTimestampMs(s);
  if (ms === null) return null;
  return { time: Math.floor(ms / 1000) as UTCTimestamp, sortKey: ms };
}

function timeToMs(t: Time): number | null {
  if (typeof t === "number") return t * 1000;
  if (typeof t === "string") {
    const ms = Date.parse(`${t}T00:00:00Z`);
    return Number.isFinite(ms) ? ms : null;
  }
  if (t && typeof t === "object" && "year" in t) {
    return Date.UTC(t.year, t.month - 1, t.day);
  }
  return null;
}

function istDayKey(raw: string): string {
  const s = raw.trim();
  if (PURE_DATE_RE.test(s)) return s;
  const ms = parseTimestampMs(s);
  if (ms === null) return s;
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: IST_TZ,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(ms);
}

function computeVisibleStartIndex(rawTimes: string[], visibleTradingDays: number): number {
  if (rawTimes.length === 0 || visibleTradingDays <= 0) return 0;
  let seenDays = 0;
  let currentDay: string | null = null;
  for (let i = rawTimes.length - 1; i >= 0; i--) {
    const day = istDayKey(rawTimes[i]);
    if (day !== currentDay) {
      currentDay = day;
      seenDays += 1;
      if (seenDays > visibleTradingDays) {
        return i + 1;
      }
    }
  }
  return 0;
}

function computeSma(values: number[], period: number): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null);
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i];
    if (i >= period) sum -= values[i - period];
    if (i >= period - 1) out[i] = sum / period;
  }
  return out;
}

function computeEma(values: number[], period: number): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null);
  if (values.length < period) return out;
  let seed = 0;
  for (let i = 0; i < period; i++) seed += values[i];
  let ema = seed / period;
  out[period - 1] = ema;
  const k = 2 / (period + 1);
  for (let i = period; i < values.length; i++) {
    ema = values[i] * k + ema * (1 - k);
    out[i] = ema;
  }
  return out;
}

function computeBoll(values: number[], period = 20, mult = 2) {
  const mid = computeSma(values, period);
  const upper: (number | null)[] = new Array(values.length).fill(null);
  const lower: (number | null)[] = new Array(values.length).fill(null);
  for (let i = period - 1; i < values.length; i++) {
    const m = mid[i];
    if (m === null) continue;
    let sq = 0;
    for (let j = i - period + 1; j <= i; j++) {
      const diff = values[j] - m;
      sq += diff * diff;
    }
    const sd = Math.sqrt(sq / period);
    upper[i] = m + mult * sd;
    lower[i] = m - mult * sd;
  }
  return { upper, mid, lower };
}

function computeMacd(values: number[], fast = 12, slow = 26, signal = 9) {
  const emaFast = computeEma(values, fast);
  const emaSlow = computeEma(values, slow);
  const dif: (number | null)[] = new Array(values.length).fill(null);
  const difNonNull: number[] = [];
  const difIndices: number[] = [];
  for (let i = 0; i < values.length; i++) {
    if (emaFast[i] !== null && emaSlow[i] !== null) {
      const val = emaFast[i]! - emaSlow[i]!;
      dif[i] = val;
      difNonNull.push(val);
      difIndices.push(i);
    }
  }
  const deaSlice = computeEma(difNonNull, signal);
  const dea: (number | null)[] = new Array(values.length).fill(null);
  const hist: (number | null)[] = new Array(values.length).fill(null);
  for (let j = 0; j < difIndices.length; j++) {
    const idx = difIndices[j];
    const s = deaSlice[j];
    if (s !== null) {
      dea[idx] = s;
      hist[idx] = dif[idx]! - s;
    }
  }
  return { dif, dea, hist };
}

function computeRsi(values: number[], period = 14): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null);
  if (values.length <= period) return out;
  let gainSum = 0;
  let lossSum = 0;
  for (let i = 1; i <= period; i++) {
    const delta = values[i] - values[i - 1];
    if (delta >= 0) gainSum += delta;
    else lossSum -= delta;
  }
  let avgGain = gainSum / period;
  let avgLoss = lossSum / period;
  out[period] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
  for (let i = period + 1; i < values.length; i++) {
    const delta = values[i] - values[i - 1];
    const gain = delta > 0 ? delta : 0;
    const loss = delta < 0 ? -delta : 0;
    avgGain = (avgGain * (period - 1) + gain) / period;
    avgLoss = (avgLoss * (period - 1) + loss) / period;
    out[i] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
  }
  return out;
}

function computeKdj(bars: NormalizedBar[], n = 9) {
  const kArr: (number | null)[] = new Array(bars.length).fill(null);
  const dArr: (number | null)[] = new Array(bars.length).fill(null);
  const jArr: (number | null)[] = new Array(bars.length).fill(null);
  if (bars.length < n) return { k: kArr, d: dArr, j: jArr };
  let prevK = 50;
  let prevD = 50;
  for (let i = n - 1; i < bars.length; i++) {
    let lowN = Infinity;
    let highN = -Infinity;
    for (let j = i - n + 1; j <= i; j++) {
      if (bars[j].low < lowN) lowN = bars[j].low;
      if (bars[j].high > highN) highN = bars[j].high;
    }
    const rsv = highN === lowN ? 50 : ((bars[i].close - lowN) / (highN - lowN)) * 100;
    const k = (2 / 3) * prevK + (1 / 3) * rsv;
    const d = (2 / 3) * prevD + (1 / 3) * k;
    const jVal = 3 * k - 2 * d;
    kArr[i] = k;
    dArr[i] = d;
    jArr[i] = jVal;
    prevK = k;
    prevD = d;
  }
  return { k: kArr, d: dArr, j: jArr };
}

interface NormalizedBar {
  rawTime: string;
  time: Time;
  sortKey: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

type BarValues = Pick<NormalizedBar, "sortKey" | "open" | "high" | "low" | "close" | "volume">;

/** One 5m NSE session is 75 bars; fewer bars than this are shown at this width rather than stretched. */
const MIN_FIT_BARS = 80;

/** True when `next` is `prev` plus one later bar, or `prev` with only its last bar changed. */
export function isAppendOrTailUpdate(prev: BarValues[], next: BarValues[]): boolean {
  if (prev === next) return true;
  if (prev.length === 0 || (next.length !== prev.length && next.length !== prev.length + 1)) return false;
  const same = (a: BarValues, b: BarValues) =>
    a.sortKey === b.sortKey && a.open === b.open && a.high === b.high && a.low === b.low && a.close === b.close && a.volume === b.volume;
  const appended = next.length === prev.length + 1;
  // an appended bar must leave every previous bar (the last one too) untouched; a tail update may change only the last
  for (let i = 0; i < (appended ? prev.length : prev.length - 1); i++) if (!same(prev[i], next[i])) return false;
  const last = prev[prev.length - 1];
  // `open` is fixed once a bar exists, so it tells a revised bar from another instrument's bar at the same time
  return appended ? next[prev.length].sortKey > last.sortKey : next[prev.length - 1].sortKey === last.sortKey && next[prev.length - 1].open === last.open;
}

/** True when `next` only adds entries after those of `prev` (markers, levels). */
export function onlyGrows<T>(prev: T[] | undefined, next: T[] | undefined): boolean {
  if (prev === next) return true;
  const p = prev ?? [];
  const n = next ?? [];
  return n.length >= p.length && p.every((x, i) => x === n[i] || JSON.stringify(x) === JSON.stringify(n[i]));
}

/** onlyGrows for levels, where an entry gaining or changing `until` (a trade closing) is applied in place. */
export function levelsGrow(prev: TradeLevel[] | undefined, next: TradeLevel[] | undefined): boolean {
  const bare = (ls: TradeLevel[] | undefined) => ls?.map(({ until: _until, ...rest }) => rest);
  return prev === next || onlyGrows(bare(prev), bare(next));
}

/** True when each server series is the old one plus appended points (its last point may be revised). */
export function indicatorsExtend(prev: Record<string, IndicatorPoint[]> | undefined, next: Record<string, IndicatorPoint[]> | undefined): boolean {
  if (prev === next) return true;
  const p = prev ?? {};
  const n = next ?? {};
  const keys = Object.keys(p);
  if (keys.length !== Object.keys(n).length) return false;
  return keys.every((k) => {
    const a = p[k];
    const b = n[k];
    if (!b || b.length < a.length) return false;
    const frozen = a.length - 1; // the last point may be revised while its bar forms
    return a.slice(0, Math.max(frozen, 0)).every((pt, i) => pt.time === b[i].time && pt.value === b[i].value) &&
      (a.length === 0 || a[frozen].time === b[frozen].time);
  });
}

function indicatorLookup(indicators: Record<string, IndicatorPoint[]> | undefined, name: string): Map<number, number> | null {
  const pts = indicators?.[name] ?? indicators?.[name.toUpperCase()];
  if (!pts) return null;
  const lookup = new Map<number, number>();
  for (const pt of pts) {
    const parsed = toChartTime(String(pt.time));
    if (parsed && Number.isFinite(pt.value)) lookup.set(parsed.sortKey, pt.value);
  }
  return lookup;
}

type ChartTheme = ReturnType<typeof getChartTheme>;

function toSeriesMarkers(markers: TradeMarker[] | undefined, bars: NormalizedBar[], t: ChartTheme): SeriesMarker<Time>[] {
  const barTimeByRaw = new Map(bars.map((b) => [b.rawTime, b.time]));
  const out: SeriesMarker<Time>[] = [];
  for (const m of markers ?? []) {
    const mapped = barTimeByRaw.get(String(m.time)) ?? toChartTime(String(m.time))?.time;
    if (!mapped) continue;
    out.push({
      time: mapped,
      position: m.side === "BUY" ? "belowBar" : "aboveBar",
      color: m.side === "BUY" ? t.upColor : t.downColor,
      shape: m.side === "BUY" ? "arrowUp" : "arrowDown",
      text: `${m.side} @ ${m.price}`,
    });
  }
  return out;
}

function addLevelLine(chart: IChartApi, l: ReturnType<typeof levelLines>[number], t: ChartTheme) {
  const s = chart.addSeries(LineSeries, {
    color: l.kind === "stop" ? t.downColor : t.upColor,
    lineWidth: 1,
    lineStyle: 2,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
  });
  s.setData(l.points);
  return { series: s, price: l.price, from: l.from, to: l.to };
}

/** An overlay's values: the server's when it has them, else computed locally unless `serverOnly`. */
export function overlayValues(
  server: (number | null)[] | null,
  serverOnly: boolean,
  compute: () => (number | null)[],
): (number | null)[] | null {
  return server ?? (serverOnly ? null : compute());
}

/** `until` (epoch seconds): the bar the position closed on; without it the level runs to the last bar. */
export interface TradeLevel { time: number; stop?: number | null; target?: number | null; until?: number }

/** One horizontal segment per non-null stop/target, from the entry bar (time, epoch seconds) to `until` or the last bar. */
export function levelLines(levels: TradeLevel[] | undefined, bars: Pick<NormalizedBar, "time" | "sortKey">[]) {
  const out: { kind: "stop" | "target"; price: number; from: number; to: number; points: { time: Time; value: number }[] }[] = [];
  for (const lv of levels ?? []) {
    for (const [kind, price] of [["stop", lv.stop], ["target", lv.target]] as const) {
      if (price == null || !Number.isFinite(price)) continue;
      const from = lv.time * 1000;
      const to = lv.until == null ? Infinity : lv.until * 1000;
      out.push({ kind, price, from, to, points: bars.filter((b) => b.sortKey >= from && b.sortKey <= to).map((b) => ({ time: b.time, value: price })) });
    }
  }
  return out;
}

interface OhlcvHover {
  timeLabel: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

interface Props {
  data: PriceBar[];
  markers?: TradeMarker[];
  indicators?: Record<string, IndicatorPoint[]>;
  height?: number;
  hideRangeSelector?: boolean;
  /** When set, initially zooms to the last N distinct trading days while keeping all bars scrollable. */
  visibleTradingDays?: number;
  /** Stop/target lines from each entry bar (epoch seconds). */
  levels?: TradeLevel[];
  /** Draw only the `indicators` given; compute no moving average locally. */
  serverIndicatorsOnly?: boolean;
  /** Bars arrive one at a time (replay): keep room for the bars to come instead of fitting the few there are. */
  streaming?: boolean;
}

export function CandlestickChart({
  data,
  markers,
  indicators,
  height = 500,
  hideRangeSelector = false,
  visibleTradingDays,
  levels,
  serverIndicatorsOnly = false,
  streaming = false,
}: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const [sub, setSub] = useState<Sub>("vol");
  const [range, setRange] = useState<Range>("ALL");
  const [overlays, setOverlays] = useState<Set<Overlay>>(new Set(["ma5", "ma20"]));
  const [showMenu, setShowMenu] = useState(false);
  const [hoverInfo, setHoverInfo] = useState<OhlcvHover | null>(null);
  const dark = useThemeDark();

  const toggleOverlay = useCallback((id: Overlay) => {
    setOverlays((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  // Deduplicate and sort ascending — required by TradingView lightweight-charts
  const normalized = useMemo<NormalizedBar[]>(() => {
    const byKey = new Map<number, NormalizedBar>();
    for (const d of data) {
      const parsed = toChartTime(String(d.time ?? ""));
      if (!parsed) continue;
      if (
        !Number.isFinite(d.open) ||
        !Number.isFinite(d.high) ||
        !Number.isFinite(d.low) ||
        !Number.isFinite(d.close)
      ) {
        continue;
      }
      byKey.set(parsed.sortKey, {
        rawTime: String(d.time),
        time: parsed.time,
        sortKey: parsed.sortKey,
        open: d.open,
        high: d.high,
        low: d.low,
        close: d.close,
        volume: Number.isFinite(d.volume) ? d.volume : 0,
      });
    }
    return Array.from(byKey.values()).sort((a, b) => a.sortKey - b.sortKey);
  }, [data]);

  // What the chart currently shows, so appended/changed bars (and the indicators, markers and levels that
  // arrive with them) can be pushed with series.update / setMarkers instead of a rebuild.
  const drawn = useRef<{
    chart: IChartApi;
    theme: ChartTheme;
    bars: NormalizedBar[];
    indicators: Props["indicators"];
    markers: Props["markers"];
    levelsProp: Props["levels"];
    candle: ISeriesApi<"Candlestick">;
    volume: ISeriesApi<"Histogram"> | null;
    markerApi: { setMarkers: (m: SeriesMarker<Time>[]) => void } | null;
    levels: { series: ISeriesApi<"Line">; price: number; from: number; to: number }[];
    lines: { series: ISeriesApi<"Line">; name: string; lookup: Map<number, number> | null }[];
    bySortKey: Map<number, NormalizedBar>;
  } | null>(null);
  // In place only with server-only indicators over the volume pane (every drawn line is then a named server series).
  const inPlaceOk = sub === "vol" && serverIndicatorsOnly;
  // The effect rebuilds when these change; they stay put while every input only grows.
  const build = useRef({ bars: normalized, indicators, markers, levels });
  const d0 = drawn.current;
  if (
    !(
      inPlaceOk && d0 &&
      isAppendOrTailUpdate(d0.bars, normalized) &&
      indicatorsExtend(d0.indicators, indicators) &&
      onlyGrows(d0.markers, markers) &&
      levelsGrow(d0.levelsProp, levels)
    )
  ) {
    build.current = { bars: normalized, indicators, markers, levels };
  }

  const isIntraday = useMemo(() => {
    // One bar: intraday unless it sits on a UTC or IST midnight (daily stamps), so a chart streamed from its
    // first bar is not rebuilt (zoom reset) when the second arrives.
    if (normalized.length === 1) return [0, 19800].every((ist) => (normalized[0].sortKey / 1000 + ist) % 86400 !== 0);
    if (normalized.length < 2) return false;
    let minDelta = Infinity;
    for (let i = 1; i < normalized.length; i++) {
      const delta = normalized[i].sortKey - normalized[i - 1].sortKey;
      if (delta > 0 && delta < minDelta) minDelta = delta;
    }
    return minDelta < 12 * 3600 * 1000;
  }, [normalized]);

  const applyVisibleRange = useCallback(
    (chart: IChartApi, bars: NormalizedBar[]) => {
      if (bars.length === 0) return;
      if (visibleTradingDays && visibleTradingDays > 0) {
        const startIdx = computeVisibleStartIndex(
          bars.map((b) => b.rawTime),
          visibleTradingDays,
        );
        chart.timeScale().setVisibleLogicalRange({
          from: startIdx - 0.5,
          to: bars.length - 0.5 + 2,
        });
        return;
      }
      const maxBars = RANGE_BARS[range];
      if (streaming && bars.length < MIN_FIT_BARS) {
        // A chart streamed from its first bar keeps this spacing as bars append; fitting one bar fills the pane with it.
        chart.timeScale().setVisibleLogicalRange({ from: -0.5, to: MIN_FIT_BARS + 1.5 });
      } else if (maxBars >= bars.length) {
        chart.timeScale().fitContent();
      } else {
        chart.timeScale().setVisibleLogicalRange({
          from: bars.length - maxBars - 0.5,
          to: bars.length - 0.5 + 2,
        });
      }
    },
    [visibleTradingDays, range, streaming],
  );

  // Build & update TradingView Lightweight Chart
  useEffect(() => {
    const el = containerRef.current;
    if (!el || normalized.length === 0) return;

    const t = getChartTheme();
    const timeOnlyFmt = new Intl.DateTimeFormat("en-IN", {
      timeZone: IST_TZ,
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
    const dayTimeFmt = new Intl.DateTimeFormat("en-IN", {
      timeZone: IST_TZ,
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
    const dateOnlyFmt = new Intl.DateTimeFormat("en-IN", {
      timeZone: IST_TZ,
      day: "2-digit",
      month: "short",
      year: "2-digit",
    });

    const chart = createChart(el, {
      autoSize: true,
      height,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: t.textColor,
        fontSize: 11,
        attributionLogo: false,
      },
      grid: {
        vertLines: { color: t.gridColor },
        horzLines: { color: t.gridColor },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
      },
      rightPriceScale: {
        borderColor: t.axisColor,
        scaleMargins: { top: 0.08, bottom: 0.25 },
      },
      timeScale: {
        borderColor: t.axisColor,
        timeVisible: isIntraday,
        secondsVisible: false,
        rightOffset: 3,
        barSpacing: isIntraday ? 8 : 6,
        // Below MIN_FIT_BARS the pane has room for the bars to come, so appended bars fill it instead of scrolling it.
        shiftVisibleRangeOnNewBar: !streaming || normalized.length >= MIN_FIT_BARS,
        minBarSpacing: 2,
        tickMarkFormatter: (time: Time, tickMarkType: TickMarkType) => {
          const ms = timeToMs(time);
          if (ms === null) return String(time);
          if (isIntraday) {
            if (tickMarkType === TickMarkType.DayOfMonth || tickMarkType === TickMarkType.Month) {
              return dayTimeFmt.format(ms);
            }
            return timeOnlyFmt.format(ms);
          }
          return dateOnlyFmt.format(ms);
        },
      },
      localization: {
        timeFormatter: (time: Time) => {
          const ms = timeToMs(time);
          if (ms === null) return String(time);
          return formatChartTimestamp(String(ms), isIntraday);
        },
      },
    });
    chartRef.current = chart;

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: t.upColor,
      downColor: t.downColor,
      borderUpColor: t.upColor,
      borderDownColor: t.downColor,
      wickUpColor: t.upColor,
      wickDownColor: t.downColor,
    });

    let volumeSeries: ISeriesApi<"Histogram"> | null = null;
    candleSeries.setData(
      normalized.map((b) => ({
        time: b.time,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      })),
    );

    // Trade markers
    const markerApi = createSeriesMarkers(candleSeries, toSeriesMarkers(markers, normalized, t));

    const levelSeries = levelLines(levels, normalized).map((l) => addLevelLine(chart, l, t));

    // Helper for server-supplied indicator lookup aligned to normalized bars
    const serverSeriesValues = (name: string): (number | null)[] | null => {
      const pts = indicators?.[name] ?? indicators?.[name.toUpperCase()];
      // an empty server series still gets a line when server-only, so points that arrive later can be drawn in place
      if (!pts || (pts.length === 0 && !serverIndicatorsOnly)) return null;
      const lookup = indicatorLookup(indicators, name)!;
      return normalized.map((b) => lookup.get(b.sortKey) ?? null);
    };

    const closes = normalized.map((b) => b.close);
    const lineSeries: NonNullable<typeof drawn.current>["lines"] = [];
    const addLineOverlay = (vals: (number | null)[] | null, color: string, lineWidth: 1 | 2 = 1, src?: string) => {
      if (!vals) return;
      const lineData = normalized
        .map((b, i) => (vals[i] !== null && Number.isFinite(vals[i]!) ? { time: b.time, value: vals[i]! } : null))
        .filter((x): x is { time: Time; value: number } => x !== null);
      if (lineData.length === 0 && !(serverIndicatorsOnly && src)) return;
      const s = chart.addSeries(LineSeries, {
        color,
        lineWidth,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      s.setData(lineData);
      if (src) lineSeries.push({ series: s, name: src, lookup: indicatorLookup(indicators, src) });
    };

    if (overlays.has("ma5")) addLineOverlay(overlayValues(serverSeriesValues("ma5"), serverIndicatorsOnly, () => computeSma(closes, 5)), OVERLAY_COLORS.ma5, 1, "ma5");
    if (overlays.has("ma10")) addLineOverlay(overlayValues(serverSeriesValues("ma10"), serverIndicatorsOnly, () => computeSma(closes, 10)), OVERLAY_COLORS.ma10, 1, "ma10");
    if (overlays.has("ma20")) addLineOverlay(overlayValues(serverSeriesValues("ma20"), serverIndicatorsOnly, () => computeSma(closes, 20)), OVERLAY_COLORS.ma20, 1, "ma20");
    if (overlays.has("ma60")) addLineOverlay(overlayValues(serverSeriesValues("ma60"), serverIndicatorsOnly, () => computeSma(closes, 60)), OVERLAY_COLORS.ma60, 1, "ma60");
    if (overlays.has("ema12")) addLineOverlay(overlayValues(serverSeriesValues("ema12"), serverIndicatorsOnly, () => computeEma(closes, 12)), OVERLAY_COLORS.ema12, 1, "ema12");
    if (overlays.has("ema26")) addLineOverlay(overlayValues(serverSeriesValues("ema26"), serverIndicatorsOnly, () => computeEma(closes, 26)), OVERLAY_COLORS.ema26, 1, "ema26");
    if (overlays.has("boll")) {
      const upper = serverSeriesValues("boll_upper");
      const mid = serverSeriesValues("boll_mid");
      const lower = serverSeriesValues("boll_lower");
      if (upper && mid && lower) {
        addLineOverlay(upper, t.bollColor, 1, "boll_upper");
        addLineOverlay(mid, t.bollColor, 1, "boll_mid");
        addLineOverlay(lower, t.bollColor, 1, "boll_lower");
      } else if (!serverIndicatorsOnly) {
        const boll = computeBoll(closes, 20, 2);
        addLineOverlay(boll.upper, t.bollColor);
        addLineOverlay(boll.mid, t.bollColor);
        addLineOverlay(boll.lower, t.bollColor);
      }
    }

    // Extra custom backend indicators
    if (indicators) {
      const known = new Set([
        "ma5", "ma10", "ma20", "ma60", "ema12", "ema26",
        "boll_upper", "boll_mid", "boll_lower",
        "macd", "macd_dif", "macd_signal", "macd_histogram",
        "rsi", "kdj", "kdj_k", "kdj_d", "kdj_j",
      ]);
      let idx = 0;
      for (const name of Object.keys(indicators)) {
        if (known.has(name.toLowerCase())) continue;
        const vals = serverSeriesValues(name);
        if (vals) {
          addLineOverlay(vals, EXTRA_COLORS[idx % EXTRA_COLORS.length], 1, name);
          idx += 1;
        }
      }
    }

    // Sub-pane (pane 1): Volume / MACD / RSI / KDJ
    if (sub === "vol") {
      const volSeries = chart.addSeries(
        HistogramSeries,
        {
          priceFormat: { type: "volume" },
          priceScaleId: "",
          lastValueVisible: false,
          priceLineVisible: false,
        },
        0,
      );
      volumeSeries = volSeries;
      volSeries.priceScale().applyOptions({
        scaleMargins: { top: 0.78, bottom: 0 },
      });
      volSeries.setData(
        normalized.map((b) => ({
          time: b.time,
          value: b.volume,
          color: b.close >= b.open ? t.volumeUp : t.volumeDown,
        })),
      );
    } else if (sub === "macd") {
      const localMacd = serverIndicatorsOnly ? null : computeMacd(closes);
      const dif = overlayValues(serverSeriesValues("macd_dif") ?? serverSeriesValues("macd"), serverIndicatorsOnly, () => localMacd!.dif);
      const dea = overlayValues(serverSeriesValues("macd_signal"), serverIndicatorsOnly, () => localMacd!.dea);
      const hist = overlayValues(serverSeriesValues("macd_histogram"), serverIndicatorsOnly, () => localMacd!.hist);
      const addSubLine = (vals: (number | null)[] | null, color: string) => {
        if (!vals) return;
        const pts = normalized
          .map((b, i) => (vals[i] !== null ? { time: b.time, value: vals[i]! } : null))
          .filter((x): x is { time: Time; value: number } => x !== null);
        if (!pts.length) return;
        const s = chart.addSeries(LineSeries, { color, lineWidth: 1, priceLineVisible: false }, 1);
        s.setData(pts);
      };
      addSubLine(dif, t.infoColor);
      addSubLine(dea, t.warningColor);
      if (hist) {
        const hSeries = chart.addSeries(HistogramSeries, { priceLineVisible: false }, 1);
        hSeries.setData(
          normalized
            .map((b, i) =>
              hist[i] !== null
                ? { time: b.time, value: hist[i]!, color: hist[i]! >= 0 ? t.upColor : t.downColor }
                : null,
            )
            .filter((x): x is { time: Time; value: number; color: string } => x !== null),
        );
      }
      chart.panes()[1]?.setStretchFactor(0.28);
    } else if (sub === "rsi") {
      const rsi = overlayValues(serverSeriesValues("rsi"), serverIndicatorsOnly, () => computeRsi(closes, 14));
      const pts = (rsi ? normalized.map((b, i) => (rsi[i] !== null ? { time: b.time, value: rsi[i]! } : null)) : [])
        .filter((x): x is { time: Time; value: number } => x !== null);
      if (pts.length) {
        const s = chart.addSeries(LineSeries, { color: t.infoColor, lineWidth: 2, priceLineVisible: false }, 1);
        s.setData(pts);
        s.createPriceLine({ price: 70, color: t.downColor, lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
        s.createPriceLine({ price: 30, color: t.upColor, lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
        chart.panes()[1]?.setStretchFactor(0.28);
      }
    } else {
      const localKdj = serverIndicatorsOnly ? null : computeKdj(normalized, 9);
      const k = overlayValues(serverSeriesValues("kdj_k") ?? serverSeriesValues("kdj"), serverIndicatorsOnly, () => localKdj!.k);
      const d = overlayValues(serverSeriesValues("kdj_d"), serverIndicatorsOnly, () => localKdj!.d);
      const jLine = overlayValues(serverSeriesValues("kdj_j"), serverIndicatorsOnly, () => localKdj!.j);
      for (const [vals, color] of [
        [k, t.infoColor],
        [d, t.warningColor],
        [jLine, "#a855f7"],
      ] as const) {
        if (!vals) continue;
        const pts = normalized
          .map((b, i) => (vals[i] !== null ? { time: b.time, value: vals[i]! } : null))
          .filter((x): x is { time: Time; value: number } => x !== null);
        if (pts.length) {
          const s = chart.addSeries(LineSeries, { color, lineWidth: 1, priceLineVisible: false }, 1);
          s.setData(pts);
        }
      }
      chart.panes()[1]?.setStretchFactor(0.28);
    }

    // Apply initial visible range (e.g. last 1D) while keeping all history scrollable
    applyVisibleRange(chart, normalized);

    // Crosshair OHLCV readout
    const bySortKey = new Map(normalized.map((b) => [b.sortKey, b]));
    const onCrosshair = (param: { time?: Time; seriesData: Map<ISeriesApi<any>, any> }) => {
      if (!param.time) {
        setHoverInfo(null);
        return;
      }
      const ms = timeToMs(param.time);
      const bar = ms !== null ? bySortKey.get(ms) : undefined;
      if (!bar) {
        setHoverInfo(null);
        return;
      }
      setHoverInfo({
        timeLabel: formatChartTimestamp(bar.rawTime, isIntraday),
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
        volume: bar.volume,
      });
    };
    chart.subscribeCrosshairMove(onCrosshair);
    drawn.current = {
      chart,
      theme: t,
      bars: normalized,
      indicators,
      markers,
      levelsProp: levels,
      candle: candleSeries,
      volume: volumeSeries,
      markerApi: markerApi ?? null,
      levels: levelSeries,
      lines: lineSeries,
      bySortKey,
    };

    return () => {
      drawn.current = null;
      chart.unsubscribeCrosshairMove(onCrosshair);
      chart.remove();
      chartRef.current = null;
    };
    // build.current (not the raw props) gates the rebuild: it only changes when an update is not in-place.
  }, [build.current.bars, build.current.indicators, build.current.markers, build.current.levels, height, sub, overlays, dark, isIntraday, applyVisibleRange, serverIndicatorsOnly]);

  // Appended/changed bar, with the indicator points, markers and levels that came with it: push them to the chart on screen.
  useEffect(() => {
    const d = drawn.current;
    if (!d || (d.bars === normalized && d.indicators === indicators && d.markers === markers && d.levelsProp === levels)) return;
    const b = normalized[normalized.length - 1];
    if (d.bars !== normalized) {
      d.candle.update({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close });
      d.volume?.update({ time: b.time, value: b.volume, color: b.close >= b.open ? d.theme.volumeUp : d.theme.volumeDown });
      d.bySortKey.set(b.sortKey, b);
      if (normalized.length === MIN_FIT_BARS) d.chart.applyOptions({ timeScale: { shiftVisibleRangeOnNewBar: true } });
    }
    for (const l of d.lines) {
      if (d.indicators !== indicators) l.lookup = indicatorLookup(indicators, l.name);
      const v = l.lookup?.get(b.sortKey);
      if (v !== undefined) l.series.update({ time: b.time, value: v });
    }
    // New lines and lines whose `until` changed are redrawn whole; the rest take the new bar if it is in range.
    const redrawn = new Set<(typeof d.levels)[number]>();
    if (d.levelsProp !== levels) {
      levelLines(levels, normalized).forEach((ln, i) => {
        const old = d.levels[i];
        if (!old) d.levels.push(addLevelLine(d.chart, ln, d.theme));
        else if (old.to !== ln.to) {
          old.series.setData(ln.points);
          old.to = ln.to;
        } else return;
        redrawn.add(d.levels[i]);
      });
    }
    for (const l of d.levels) if (!redrawn.has(l) && b.sortKey >= l.from && b.sortKey <= l.to) l.series.update({ time: b.time, value: l.price });
    if (d.markers !== markers) d.markerApi?.setMarkers(toSeriesMarkers(markers, normalized, d.theme));
    d.bars = normalized;
    d.indicators = indicators;
    d.markers = markers;
    d.levelsProp = levels;
  }, [normalized, indicators, markers, levels]);

  if (data.length === 0) {
    return <div className="text-muted-foreground text-sm p-4">{i18n.t("charts.noPriceData")}</div>;
  }

  const latest = normalized[normalized.length - 1];
  const readout: OhlcvHover | null = hoverInfo
    ? hoverInfo
    : latest
      ? {
          timeLabel: formatChartTimestamp(latest.rawTime, isIntraday),
          open: latest.open,
          high: latest.high,
          low: latest.low,
          close: latest.close,
          volume: latest.volume,
        }
      : null;

  return (
    <div>
      <div className="flex items-center gap-2 mb-1.5 flex-wrap">
        {!hideRangeSelector && (
          <>
            <div className="flex gap-1">
              {(["1M", "3M", "6M", "1Y", "ALL"] as Range[]).map((r) => (
                <button
                  key={r}
                  type="button"
                  onClick={() => setRange(r)}
                  className={cn(
                    "px-2 py-0.5 text-xs rounded",
                    range === r ? "bg-accent text-accent-foreground font-medium" : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {r}
                </button>
              ))}
            </div>
            <span className="text-border">|</span>
          </>
        )}
        <div className="relative">
          <button
            type="button"
            onClick={() => setShowMenu((v) => !v)}
            className="flex items-center gap-1 px-2 py-0.5 text-xs rounded text-muted-foreground hover:text-foreground"
          >
            Indicators ({overlays.size}) <ChevronDown className="h-3 w-3" />
          </button>
          {showMenu && (
            <div className="absolute left-0 top-full mt-1 z-30 bg-popover border border-border rounded-md shadow-lg p-2 min-w-[140px]">
              {OVERLAY_OPTIONS.map((opt) => (
                <label
                  key={opt.id}
                  className="flex items-center gap-2 px-1.5 py-1 text-xs cursor-pointer hover:bg-accent rounded"
                >
                  <input
                    type="checkbox"
                    checked={overlays.has(opt.id)}
                    onChange={() => toggleOverlay(opt.id)}
                    className="rounded"
                  />
                  <span>{opt.label}</span>
                </label>
              ))}
            </div>
          )}
        </div>
        <span className="text-border">|</span>
        <div className="flex gap-1">
          {(["vol", "macd", "rsi", "kdj"] as Sub[]).map((s) => (
            <button
              key={s}
              type="button"
              onClick={() => setSub(s)}
              className={cn(
                "px-2 py-0.5 text-xs rounded uppercase",
                sub === s ? "bg-accent text-accent-foreground font-medium" : "text-muted-foreground hover:text-foreground",
              )}
            >
              {s}
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={() => {
            if (chartRef.current) applyVisibleRange(chartRef.current, normalized);
          }}
          title="Reset view"
          className="ml-auto inline-flex items-center gap-1 px-2 py-0.5 text-xs rounded text-muted-foreground hover:text-foreground"
        >
          <RotateCcw className="h-3 w-3" />
          <span>Reset</span>
        </button>
      </div>

      {/* TradingView-style OHLCV readout bar */}
      {readout && (
        <div className="mb-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 px-1 font-mono text-[11px] tabular-nums text-muted-foreground">
          <span className="text-foreground/90 font-medium">{readout.timeLabel}</span>
          <span>O <strong className="text-foreground">{readout.open.toFixed(2)}</strong></span>
          <span>H <strong className="text-foreground">{readout.high.toFixed(2)}</strong></span>
          <span>L <strong className="text-foreground">{readout.low.toFixed(2)}</strong></span>
          <span>
            C{" "}
            <strong className={readout.close >= readout.open ? "text-success" : "text-danger"}>
              {readout.close.toFixed(2)}
            </strong>
          </span>
          <span>Vol <strong className="text-foreground">{abbreviateNum(readout.volume)}</strong></span>
        </div>
      )}

      <div ref={containerRef} style={{ height }} className="w-full" />
    </div>
  );
}

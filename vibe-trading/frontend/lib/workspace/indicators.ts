import { registerIndicator, type IndicatorInput, type IndicatorSource } from "openalgo-charts";
import { createTier2Indicator, type Tier2Context, type Tier2Point } from "openalgo-charts/indicators";
import { api, type IndicatorCatalogueEntry } from "@/lib/api";
import { barFromPayload } from "@/lib/reducers";
import { getStreamClient } from "@/lib/stream";
import { historyWindow, instrumentId, intervalSeconds } from "./feed";

/** Shown the first time someone opens the page. */
export const DEFAULT_INDICATORS = ["server:vwap", "server:rsi"] as const;

/** Bars before the first one on screen, so that an average has settled when it gets there. */
const WARM_UP_BARS = 300;
const DAY = 86_400;
const IST_OFFSET = 19_800;
/** The backend stores a finished minute some seconds after the stream closes its bar. */
const SETTLE_MS = 15_000;
/** Answers each indicator keeps, one for a stock, interval and settings. */
const KEPT_ANSWERS = 8;
// Checked with the dataviz validator on both chart backgrounds, #ffffff and #0d0e12, in this order.
const PLOT_COLORS = ["#338ced", "#e76624", "#009a7c", "#c07f00", "#e24d8b", "#0a9a20", "#8a76e8", "#e0484a"];

type Param = IndicatorCatalogueEntry["params"][number];
/** Points for the bars from `from` to `to`, both bar times. */
type Answer = { from: number; to: number; points: Tier2Point[] };

function toInput({ name, type, default: value }: Param): IndicatorInput {
  const base = { key: name, label: name };
  if (type === "bool") return { ...base, type: "boolean", default: value === true };
  if (type === "source") return { ...base, type: "source", default: value as IndicatorSource };
  if (type === "int" || type === "float") return { ...base, type: "number", default: Number(value) };
  return { ...base, type: "text", default: String(value) };
}

/** VWAP's catalogue has its line twice, and its bands on. */
function tidy(entry: IndicatorCatalogueEntry): IndicatorCatalogueEntry {
  if (entry.id !== "vwap") return entry;
  return {
    ...entry,
    plots: entry.plots.filter(({ key }) => key !== "value"),
    params: entry.params.map((param) => (param.name === "showBand1" ? { ...param, default: false } : param)),
  };
}

function toIndicator(catalogued: IndicatorCatalogueEntry, position: number) {
  const { id, name, category, placement, params, plots, levels } = tidy(catalogued);
  // shortcut: the catalogue does not list a select's choices, so it keeps the backend's default; add it when it does.
  const inputs = params.filter(({ type }) => type !== "select").map(toInput);
  const keys = inputs.map(({ key }) => key);
  /** The points a fetch gave, for the subscription of the same chart context to compare with. */
  const known = new WeakMap<object, Tier2Point[]>();
  /** The last answers, newest last: a refresh makes the library drop every point and ask again. */
  const kept = new Map<string, Answer>();

  const chosen = (ctx: Tier2Context) => Object.fromEntries(keys.map((key) => [key, ctx.settings[key]]));
  const answerKey = (ctx: Tier2Context) => {
    const { symbol, exchange, interval } = ctx.dataContext ?? {};
    return JSON.stringify([exchange, symbol, interval, chosen(ctx)]);
  };
  const keep = (ctx: Tier2Context, { from, to, points }: Answer) => {
    const key = answerKey(ctx);
    const last = kept.get(key);
    // An update covers the bars its subscription began with; older pages or a newer bar may be on screen already.
    const old = last && last.from <= to && last.to >= from ? last : { from, to, points: [] };
    kept.delete(key);
    kept.set(key, {
      from: Math.min(from, old.from),
      to: Math.max(to, old.to),
      points: [...old.points.filter(({ time }) => time < from), ...points, ...old.points.filter(({ time }) => time > to)],
    });
    if (kept.size > KEPT_ANSWERS) kept.delete(kept.keys().next().value!);
  };
  /** Takes out the kept answer if it reaches back far enough and only the newest two bars can be missing from it. */
  const takeKept = (ctx: Tier2Context): Answer | undefined => {
    const key = answerKey(ctx);
    const old = kept.get(key);
    if (!old || old.from > ctx.from || old.to > ctx.to || old.to < (ctx.bars.at(-3)?.time ?? ctx.from)) return undefined;
    kept.delete(key);
    // Without the points of bars the chart has let go, so that a chart left open for weeks keeps no more than it shows.
    return { from: ctx.from, to: old.to, points: old.points.filter(({ time }) => time >= ctx.from) };
  };

  /** Every point from `from` to the end of the bar that starts at `lastBar`. */
  // shortcut: the backend reads at most 20,000 bars, warm-up included; ask for less when the chart's maxBars grows.
  const compute = async (ctx: Tier2Context, from: number, lastBar: number, signal?: AbortSignal) => {
    const { symbol = "", exchange = "", interval = "" } = ctx.dataContext ?? {};
    const warm = historyWindow(interval, from, WARM_UP_BARS).from + IST_OFFSET;
    const body = {
      exchange,
      symbol,
      interval,
      id,
      params: chosen(ctx),
      // From midnight in India: a session average has to start with the session.
      from: warm - (warm % DAY) - IST_OFFSET,
      to: lastBar + intervalSeconds(interval) - 1,
    };
    const answer = await api.computeIndicator(body, signal);
    const byTime = new Map<number, Record<string, number>>();
    for (const { key } of plots) {
      for (const { time, value } of answer[`${id}.${key}`] ?? []) {
        const at = Number(time);
        if (at < from) continue;
        const values = byTime.get(at) ?? {};
        values[key] = value;
        byTime.set(at, values);
      }
    }
    return byTime;
  };
  const toPoints = (byTime: Map<number, Tier2Point["values"]>): Tier2Point[] =>
    Array.from(byTime, ([time, values]) => ({ time, values }));

  return createTier2Indicator({
    id: `server:${id}`,
    name,
    category,
    placement: placement === "overlay" ? "onchart" : "pane",
    inputs,
    refetchOn: keys,
    // Neighbours in the catalogue start at different colours, so that two lines on the price can be told apart.
    // shortcut: colours repeat after eight plots, which one indicator has; give it its own look if people use it.
    plots: plots.map(({ key, kind, title }, i) => ({
      key,
      type: kind,
      title,
      style: { color: PLOT_COLORS[(position + i) % PLOT_COLORS.length] },
    })),
    levels: () => levels.map(({ value }) => ({ price: value })),

    fetch: async (ctx) => {
      const answer = takeKept(ctx) ?? {
        from: ctx.from,
        to: ctx.to,
        points: toPoints(await compute(ctx, ctx.from, ctx.to, ctx.signal)),
      };
      // For a kept answer this runs before the library subscribes, which is how `subscribe` tells it is one.
      if (ctx.dataContext) known.set(ctx.dataContext, answer.points);
      keep(ctx, answer);
      const byTime = new Map(answer.points.map(({ time, values }) => [time, values]));
      // The library repeats the last point until the next one. A bar without a value must stay empty instead;
      // only the newest bar, which may still be forming, and bars newer than a kept answer keep the last value.
      for (const { time } of ctx.bars.slice(0, -1)) {
        if (time >= ctx.from && time <= answer.to && !byTime.has(time)) byTime.set(time, {});
      }
      return toPoints(byTime);
    },

    // The chart may load everything again right after a close, before the backend has the bar's last minute,
    // and then subscribes anew. So a bar that only just opened also asks for a second reading.
    subscribe: (ctx, push) => {
      const { symbol = "", exchange = "", interval = "" } = ctx.dataContext ?? {};
      const instrument = instrumentId(symbol, exchange);
      let timer: ReturnType<typeof setTimeout> | undefined;
      let running: AbortController | undefined;

      const update = async (lastBar: number) => {
        running?.abort();
        const { signal } = (running = new AbortController());
        const points = toPoints(await compute(ctx, ctx.from, lastBar, signal));
        if (signal.aborted) return;
        keep(ctx, { from: ctx.from, to: lastBar, points });
        const before = ctx.dataContext && known.get(ctx.dataContext);
        if (ctx.dataContext) known.set(ctx.dataContext, points);
        const old = new Map(before?.map(({ time, values }) => [time, JSON.stringify(values)]));
        for (const point of points) {
          // Each push redraws the whole line, so with nothing to compare with only the newest two go out.
          const fresh = before
            ? old.get(point.time) !== JSON.stringify(point.values)
            : point.time >= lastBar - intervalSeconds(interval);
          if (fresh) push(point);
        }
      };
      const schedule = (lastBar: number, delay: number) => {
        clearTimeout(timer);
        // A failed update leaves the line as it is; the next close brings the missing points too.
        timer = setTimeout(() => void update(lastBar).catch(() => {}), delay);
      };

      // The newest bar has just opened, or has just closed and the next one is not here yet.
      const sinceOpen = Date.now() - ctx.to * 1000;
      const length = intervalSeconds(interval) * 1000;
      const wait = SETTLE_MS - (sinceOpen < length ? sinceOpen : sinceOpen - length);
      const fromKept = !!ctx.dataContext && known.has(ctx.dataContext);
      if (wait > 0 || fromKept) schedule(ctx.to, Math.max(wait, 0));
      const off = getStreamClient().on(({ type, payload }) => {
        if (type !== "bar") return;
        const bar = barFromPayload(payload);
        if (bar?.closed && bar.instrument === instrument && bar.interval === interval)
          schedule(Number(bar.time), SETTLE_MS);
      });
      return () => {
        off();
        clearTimeout(timer);
        running?.abort();
      };
    },
  });
}

/** Safe to call twice. */
export function registerServerIndicators(catalogue: IndicatorCatalogueEntry[]): void {
  catalogue.map(toIndicator).forEach(registerIndicator);
}

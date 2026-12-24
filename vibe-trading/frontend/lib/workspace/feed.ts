import type { Bar, DataFeed } from "openalgo-charts";
import { api } from "@/lib/api";
import { barFromPayload } from "@/lib/reducers";
import type { BarSeed, StreamClient } from "@/lib/stream";

const DAY = 86_400;
/** 09:15 to 15:30. */
const SESSION_MINUTES = 375;
const UNIT_SECONDS: Record<string, number> = { m: 60, h: 3600, d: DAY };

/** The backend's name for a stock, as the stream and the history both use it. */
export const instrumentId = (symbol: string, exchange: string): string => `${exchange}:${symbol}`;

export const intervalSeconds = (interval: string): number => parseInt(interval, 10) * UNIT_SECONDS[interval.slice(-1)];

/** A window in UTC seconds, ending just before `before`, that holds at least `countBack` bars. */
export function historyWindow(interval: string, before: number, countBack: number): { from: number; to: number } {
  const minutes = Math.min(intervalSeconds(interval) / 60, SESSION_MINUTES);
  const tradingDays = Math.ceil((countBack * minutes) / SESSION_MINUTES);
  // Weekends, and five days more for holidays.
  const days = Math.ceil((tradingDays * 7) / 5) + 5;
  return { from: before - days * DAY, to: before - 1 };
}

const nowSeconds = () => Math.floor(Date.now() / 1000);

export function createFeed({
  client,
  onFirstLoad,
}: {
  client: StreamClient;
  onFirstLoad(instrument: string, interval: string, bars: Bar[]): void;
}): DataFeed {
  let loaded = "";
  let paged = "";
  let emptyPages = 0;

  return {
    getBars: async ({ symbol, exchange, interval, from, to = nowSeconds(), countBack, signal }) => {
      const instrument = instrumentId(symbol, exchange);
      const end = Math.floor(to);
      let start = from === undefined ? undefined : Math.floor(from);
      if (start === undefined || interval !== "1d") {
        // The library counts clock time, but an intraday chart has bars for a quarter of the day only.
        const count = countBack ?? (start === undefined ? 500 : Math.ceil((end - start) / intervalSeconds(interval)));
        start = Math.min(start ?? end, historyWindow(interval, end + 1, count).from);
      }
      const { bars } = await api.getChartHistory(instrument, { interval, from: start, to: end }, signal);
      emptyPages = 0;
      const key = `${instrument}|${interval}`;
      if (key !== loaded) {
        loaded = bars.length ? key : "";
        onFirstLoad(instrument, interval, bars);
      }
      return bars;
    },

    getBarsPage: async ({ symbol, exchange, interval, before, countBack, signal }) => {
      const window = historyWindow(interval, before, countBack);
      const instrument = instrumentId(symbol, exchange);
      const page = await api.getChartHistory(instrument, { interval, ...window }, signal);
      const bars = page.bars.filter((bar, i, all) => bar.time < before && bar.time !== all[i - 1]?.time);
      const key = `${instrument}|${interval}`;
      if (key !== paged) emptyPages = 0;
      paged = key;
      emptyPages = bars.length ? 0 : emptyPages + 1;
      // One empty page can be a long holiday; two in a row are the start of the history.
      return { bars, hasMore: emptyPages < 2, nextBefore: bars[0]?.time ?? window.from };
    },

    subscribeBars: ({ symbol, exchange, interval }, onBar, opts) => {
      const instrument = instrumentId(symbol, exchange);
      let last = opts?.seedFrom;
      let lastClosed = false;
      /** The stream saw only the end of this bar, so its open, high, low and volume are not the whole bar's. */
      let partial = false;
      const seed = (): BarSeed | undefined => {
        if (!last) return undefined;
        const bar = { ...last, volume: last.volume ?? 0 };
        const closed = lastClosed || nowSeconds() >= last.time + intervalSeconds(interval);
        if (closed) return { lastClosed: bar };
        // Without a seed the server keeps calling the bar provisional, and the chart fills it in from history.
        return partial ? undefined : { currentBucket: bar };
      };
      const off = client.on(({ type, payload }) => {
        if (type === "resync_required" || (type === "stream_opened" && payload.resumed === false)) opts?.onResync?.();
        if (type !== "bar") return;
        const frame = barFromPayload(payload);
        if (frame?.instrument !== instrument || frame.interval !== interval) return;
        const { open, high, low, close, volume } = frame;
        last = { time: Number(frame.time), open, high, low, close, volume };
        lastClosed = frame.closed;
        partial = payload.provisional === true;
        onBar(last, { provisional: partial });
      });
      client.subscribeBars([{ instrument, interval, seed }]);
      return () => {
        off();
        client.unsubscribeBars([{ instrument, interval }]);
      };
    },
  };
}

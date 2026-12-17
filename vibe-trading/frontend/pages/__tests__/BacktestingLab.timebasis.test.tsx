/**
 * Time basis: the run result (trades, round trips, indicator points) and the market-history
 * bars are all true UTC epoch seconds of the IST bar stamp. The lab hands them to the real
 * CandlestickChart in the shapes the page builds; each must land on its own bar.
 */
import { describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";

const h = vi.hoisted(() => ({ series: [] as { setData: ReturnType<typeof vi.fn> }[], markers: [] as unknown[] }));
vi.mock("lightweight-charts", () => ({
  CandlestickSeries: "c", HistogramSeries: "h", LineSeries: "l",
  ColorType: { Solid: "solid" }, CrosshairMode: { Normal: 0 }, TickMarkType: {},
  createSeriesMarkers: (_s: unknown, markers: unknown) => {
    h.markers = markers as unknown[];
    return { setMarkers: vi.fn() };
  },
  createChart: () => ({
    addSeries: () => {
      const s = { setData: vi.fn(), update: vi.fn(), priceScale: () => ({ applyOptions: vi.fn() }), createPriceLine: vi.fn() };
      h.series.push(s);
      return s;
    },
    remove: vi.fn(), panes: () => [], subscribeCrosshairMove: vi.fn(), unsubscribeCrosshairMove: vi.fn(),
    timeScale: () => ({ fitContent: vi.fn(), setVisibleLogicalRange: vi.fn() }),
  }),
}));

import { CandlestickChart } from "@/components/charts/CandlestickChart";

// 5m bars 10:55, 11:00, 11:05 IST on 23 Sep 2026 = 05:25Z.. (getChartHistory: wire t ms / 1000, page: String()).
const T = [1790141100, 1790141400, 1790141700];
const bars = T.map((t) => ({ time: String(t), open: 10, high: 12, low: 9, close: 11, volume: 5 }));
const ENTRY = 1790141400; // research trades[].time / round_trips[].entry_time of the 11:00 bar

describe("lab time basis on CandlestickChart", () => {
  it("puts the marker, the levels and a server indicator point on the entry bar", () => {
    h.series.length = 0;
    render(
      <CandlestickChart
        data={bars}
        markers={[{ time: String(ENTRY), side: "BUY", price: 10.5 }]}
        levels={[{ time: ENTRY, stop: 9.5, target: 11.5 }]}
        indicators={{ "vwap.vwap": [{ time: String(ENTRY), value: 10.8 }] }}
        serverIndicatorsOnly
      />,
    );
    const [candle, stop, target, vwap] = h.series; // build order: candle, level lines, overlays
    const candleTimes = candle.setData.mock.calls[0][0].map((b: { time: number }) => b.time);
    expect(candleTimes).toEqual(T);
    expect(h.markers).toEqual([expect.objectContaining({ time: ENTRY })]);
    expect(stop.setData).toHaveBeenCalledWith([{ time: ENTRY, value: 9.5 }, { time: T[2], value: 9.5 }]);
    expect(target.setData).toHaveBeenCalledWith([{ time: ENTRY, value: 11.5 }, { time: T[2], value: 11.5 }]);
    expect(vwap.setData).toHaveBeenCalledWith([{ time: ENTRY, value: 10.8 }]);
  });
});

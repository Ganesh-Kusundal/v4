import { describe, expect, it, vi, beforeEach } from "vitest";
import { render } from "@testing-library/react";

const h = vi.hoisted(() => ({ fitContent: vi.fn(), setVisibleLogicalRange: vi.fn(), options: [] as Record<string, unknown>[] }));
vi.mock("lightweight-charts", () => {
  const mkSeries = () => ({ setData: vi.fn(), update: vi.fn(), priceScale: () => ({ applyOptions: vi.fn() }), createPriceLine: vi.fn() });
  return {
    CandlestickSeries: "c", HistogramSeries: "h", LineSeries: "l",
    ColorType: { Solid: "solid" }, CrosshairMode: { Normal: 0 }, TickMarkType: {},
    createSeriesMarkers: () => ({ setMarkers: vi.fn() }),
    createChart: (_el: unknown, options: Record<string, unknown>) => {
      h.options.push(options);
      return {
        addSeries: mkSeries, remove: vi.fn(), panes: () => [], subscribeCrosshairMove: vi.fn(), unsubscribeCrosshairMove: vi.fn(),
        applyOptions: vi.fn(),
        timeScale: () => ({ fitContent: h.fitContent, setVisibleLogicalRange: h.setVisibleLogicalRange }),
      };
    },
  };
});

import { CandlestickChart } from "../CandlestickChart";

const one = [{ time: "1700000000", open: 10, high: 12, low: 9, close: 11, volume: 5 }];
const shift = () => (h.options.at(-1)?.timeScale as { shiftVisibleRangeOnNewBar?: boolean }).shiftVisibleRangeOnNewBar;

describe("CandlestickChart streaming", () => {
  beforeEach(() => { h.fitContent.mockClear(); h.setVisibleLogicalRange.mockClear(); h.options.length = 0; });

  it("a streaming chart of one bar keeps room for the bars to come; a static one fits its bars", () => {
    render(<CandlestickChart data={one} serverIndicatorsOnly streaming />);
    expect(h.setVisibleLogicalRange).toHaveBeenCalled();
    expect(h.fitContent).not.toHaveBeenCalled();
    expect(shift()).toBe(false);

    h.setVisibleLogicalRange.mockClear();
    render(<CandlestickChart data={one} serverIndicatorsOnly />);
    expect(h.fitContent).toHaveBeenCalled();
    expect(h.setVisibleLogicalRange).not.toHaveBeenCalled();
    expect(shift()).toBe(true);
  });
});

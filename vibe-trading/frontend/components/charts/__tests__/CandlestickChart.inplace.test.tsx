import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render } from "@testing-library/react";

const h = vi.hoisted(() => ({ series: [] as { setData: ReturnType<typeof vi.fn>; update: ReturnType<typeof vi.fn> }[], charts: 0, setMarkers: vi.fn() }));
vi.mock("lightweight-charts", () => {
  const mkSeries = () => {
    const s = { setData: vi.fn(), update: vi.fn(), priceScale: () => ({ applyOptions: vi.fn() }), createPriceLine: vi.fn() };
    h.series.push(s);
    return s;
  };
  return {
    CandlestickSeries: "c", HistogramSeries: "h", LineSeries: "l",
    ColorType: { Solid: "solid" }, CrosshairMode: { Normal: 0 }, TickMarkType: {},
    createSeriesMarkers: () => ({ setMarkers: h.setMarkers }),
    createChart: () => {
      h.charts += 1;
      return {
        addSeries: mkSeries, remove: vi.fn(), panes: () => [], subscribeCrosshairMove: vi.fn(), unsubscribeCrosshairMove: vi.fn(),
        timeScale: () => ({ fitContent: vi.fn(), setVisibleLogicalRange: vi.fn() }),
      };
    },
  };
});

import { CandlestickChart } from "../CandlestickChart";

const bar = (t: number, close = 10) => ({ time: String(t), open: 10, high: 12, low: 9, close, volume: 5 });
const base = [bar(1_700_000_000), bar(1_700_000_060)];

describe("CandlestickChart in-place updates", () => {
  beforeEach(() => { h.series.length = 0; h.charts = 0; h.setMarkers.mockClear(); });

  it("updates series in place for an appended bar and a changed last bar, and levels follow", () => {
    const levels = [{ time: 1_700_000_000, stop: 9, target: null }];
    const { rerender } = render(<CandlestickChart data={base} serverIndicatorsOnly levels={levels} />);
    expect(h.charts).toBe(1);
    const [candle, level, volume] = h.series; // build order: candle, level line, volume
    const next = [...base, bar(1_700_000_120)];
    rerender(<CandlestickChart data={next} serverIndicatorsOnly levels={levels} />);
    expect(h.charts).toBe(1);
    expect(candle.update).toHaveBeenCalledTimes(1);
    expect(volume.update).toHaveBeenCalledTimes(1);
    expect(level.update).toHaveBeenCalledWith({ time: 1_700_000_120, value: 9 });
    rerender(<CandlestickChart data={[...base, bar(1_700_000_120, 11)]} serverIndicatorsOnly levels={levels} />);
    expect(h.charts).toBe(1);
    expect(candle.update).toHaveBeenCalledTimes(2);
  });

  it("a chart streamed from its first intraday bar is built once", () => {
    const { rerender } = render(<CandlestickChart data={[base[0]]} serverIndicatorsOnly />);
    rerender(<CandlestickChart data={base} serverIndicatorsOnly />);
    rerender(<CandlestickChart data={[...base, bar(1_700_000_120)]} serverIndicatorsOnly />);
    expect(h.charts).toBe(1);
  });

  it("rebuilds for any other change, and by default (local averages drawn)", () => {
    const { rerender } = render(<CandlestickChart data={base} serverIndicatorsOnly />);
    rerender(<CandlestickChart data={[bar(1_600_000_000), bar(1_600_000_060)]} serverIndicatorsOnly />);
    expect(h.charts).toBe(2);
    h.charts = 0;
    const d = render(<CandlestickChart data={base} />);
    d.rerender(<CandlestickChart data={[...base, bar(1_700_000_120)]} />);
    expect(h.charts).toBe(2);
  });

  const T0 = 1_700_000_000;
  const many = (n: number) => Array.from({ length: n }, (_, i) => bar(T0 + i * 60, 10 + (i % 7)));
  const pts = (n: number) => Array.from({ length: n }, (_, i) => ({ time: String(T0 + i * 60), value: 10 + i }));

  it("keeps server indicator lines in place: extended indicators update each line, no rebuild", () => {
    const ind = (n: number) => ({ ma5: pts(n), vwap: pts(n) });
    const { rerender } = render(<CandlestickChart data={many(3)} serverIndicatorsOnly indicators={ind(3)} />);
    const lines = h.series.slice(1, 3); // candle, ma5, vwap, volume
    rerender(<CandlestickChart data={many(4)} serverIndicatorsOnly indicators={ind(4)} />);
    expect(h.charts).toBe(1);
    for (const l of lines) expect(l.update).toHaveBeenCalledWith({ time: T0 + 180, value: 13 });
  });

  it("applies a marker and a level that arrive with the appended bar in place", () => {
    const { rerender } = render(<CandlestickChart data={many(3)} serverIndicatorsOnly markers={[]} levels={[]} />);
    const before = h.series.length;
    const m = [{ time: String(T0 + 180), side: "BUY" as const, price: 12 }];
    rerender(<CandlestickChart data={many(4)} serverIndicatorsOnly markers={m} levels={[{ time: T0 + 180, stop: 9, target: null }]} />);
    expect(h.charts).toBe(1);
    expect(h.setMarkers).toHaveBeenLastCalledWith([expect.objectContaining({ time: T0 + 180 })]);
    expect(h.series.length).toBe(before + 1);
    expect(h.series[before].setData).toHaveBeenCalledWith([{ time: T0 + 180, value: 9 }]);
  });

  it("does not extend an ended level and applies a level's new `until` in place", () => {
    const { rerender } = render(<CandlestickChart data={many(3)} serverIndicatorsOnly levels={[{ time: T0, stop: 9, until: T0 + 60 }, { time: T0 + 60, stop: 8 }]} />);
    const [, ended, open] = h.series; // candle, ended level, open level, volume
    rerender(<CandlestickChart data={many(4)} serverIndicatorsOnly levels={[{ time: T0, stop: 9, until: T0 + 60 }, { time: T0 + 60, stop: 8 }]} />);
    expect(h.charts).toBe(1);
    expect(ended.update).not.toHaveBeenCalled();
    expect(open.update).toHaveBeenCalledWith({ time: T0 + 180, value: 8 });
    // The open position closes on the next bar (a replayed exit): its line is cut there, no rebuild.
    rerender(<CandlestickChart data={many(5)} serverIndicatorsOnly levels={[{ time: T0, stop: 9, until: T0 + 60 }, { time: T0 + 60, stop: 8, until: T0 + 120 }]} />);
    expect(h.charts).toBe(1);
    expect(open.setData).toHaveBeenLastCalledWith([{ time: T0 + 60, value: 8 }, { time: T0 + 120, value: 8 }]);
    rerender(<CandlestickChart data={many(6)} serverIndicatorsOnly levels={[{ time: T0, stop: 9, until: T0 + 60 }, { time: T0 + 60, stop: 8, until: T0 + 120 }]} />);
    expect(open.update).toHaveBeenCalledTimes(1);
  });

  it("rebuilds exactly once, with the current data, on a non-append change after in-place updates", () => {
    const { rerender } = render(<CandlestickChart data={many(3)} serverIndicatorsOnly />);
    for (const n of [4, 5, 6]) rerender(<CandlestickChart data={many(n)} serverIndicatorsOnly />);
    expect(h.charts).toBe(1);
    const before = h.series.length;
    const edited = many(6);
    edited[1] = { ...edited[1], close: 99 };
    rerender(<CandlestickChart data={edited} serverIndicatorsOnly />);
    expect(h.charts).toBe(2);
    const rows = h.series[before].setData.mock.calls[0][0];
    expect(rows).toHaveLength(6);
    expect(rows[1].close).toBe(99);
  });

  it("serverIndicatorsOnly draws no locally computed MACD, RSI or KDJ (control: default does)", () => {
    for (const sub of ["macd", "rsi", "kdj"]) {
      for (const serverOnly of [true, false]) {
        const { getByText, unmount } = render(<CandlestickChart data={many(60)} serverIndicatorsOnly={serverOnly} />);
        h.series.length = 0;
        fireEvent.click(getByText(sub)); // rebuild with the sub-pane selected; the candle series is always built
        if (serverOnly) expect(h.series.length, `${sub} serverOnly`).toBe(1);
        else expect(h.series.length, `${sub} default`).toBeGreaterThan(1);
        unmount();
      }
    }
  });
});

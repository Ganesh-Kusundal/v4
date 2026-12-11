import { beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";
import type { Mock } from "vitest";
import { OptionsPayoffChart } from "../OptionsPayoffChart";

vi.mock("@/lib/echarts", () => ({
  echarts: { init: vi.fn() },
  CHART_GROUP: "quant-charts",
  connectCharts: vi.fn(),
}));

import { echarts } from "@/lib/echarts";

interface FakeChart {
  setOption: Mock;
  resize: Mock;
  dispose: Mock;
  group: string;
}

interface SeriesSlice {
  name?: string;
  itemStyle?: { color?: string };
  lineStyle?: { color?: string };
}

const charts: FakeChart[] = [];

function lastOption(): Record<string, unknown> {
  const chart = charts[charts.length - 1];
  const call = chart.setOption.mock.calls[chart.setOption.mock.calls.length - 1];
  return call[0] as Record<string, unknown>;
}

beforeEach(() => {
  charts.length = 0;
  vi.mocked(echarts.init).mockImplementation((() => {
    const chart: FakeChart = { setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn(), group: "" };
    charts.push(chart);
    return chart;
  }) as unknown as typeof echarts.init);
});

describe("legend swatch colors stay in sync with line colors", () => {
  it("OptionsPayoffChart pins the spot axis to the data extents and syncs the legend color", () => {
    render(
      <OptionsPayoffChart
        curve={{ spot: [80, 90, 100, 110, 120], pnl: [-120, -60, 40, 140, 240] }}
        entrySpot={100}
        breakevens={[96]}
      />,
    );

    const option = lastOption();
    const xAxis = option.xAxis as { min?: unknown; max?: unknown };
    expect(xAxis.min).toBe("dataMin");
    expect(xAxis.max).toBe("dataMax");

    const pnlSeries = (option.series as SeriesSlice[])[0];
    expect(pnlSeries.itemStyle?.color).toBeDefined();
    expect(pnlSeries.itemStyle?.color).toBe(pnlSeries.lineStyle?.color);
  });

  it("OptionsPayoffChart overlays backend alternative curves on the shared spot grid", () => {
    const comparisonCurves = [
      { label: "Strategy B", curve: { spot: [80, 100, 120], pnl: [-20, 10, 30] } },
    ];
    render(
      <OptionsPayoffChart
        curve={{ spot: [80, 100, 120], pnl: [-10, 20, 40] }}
        entrySpot={100}
        breakevens={[96]}
        comparisonCurves={comparisonCurves}
      />,
    );

    const option = lastOption();
    const series = option.series as Array<{ name?: string; data?: [number, number][]; lineStyle?: { color?: string } }>;
    expect(series.find((entry) => entry.name === "Strategy B")?.data).toEqual([
      [80, -20],
      [100, 10],
      [120, 30],
    ]);
    const baseColor = series[0].lineStyle?.color;
    const comparisonColor = series.find((entry) => entry.name === "Strategy B")?.lineStyle?.color;
    expect(comparisonColor).toBeDefined();
    expect(comparisonColor).not.toBe(baseColor);
    expect((option.legend as { data: string[] }).data).toContain("Strategy B");
  });
});

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BacktestingLab } from "../BacktestingLab";

const apiMock = vi.hoisted(() => ({
  submitRun: vi.fn(),
  getRun: vi.fn(),
  getBacktestStrategies: vi.fn(),
  getIndicatorCatalogue: vi.fn(),
  computeIndicator: vi.fn(),
  getChartHistory: vi.fn(),
}));
const chartProps = vi.hoisted(() => ({ candle: [] as Array<Record<string, unknown>>, equity: [] as Array<Record<string, unknown>> }));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

vi.mock("@/components/charts/CandlestickChart", () => ({
  CandlestickChart: (props: Record<string, unknown>) => {
    chartProps.candle.push(props);
    return <div data-testid="candles" />;
  },
}));

vi.mock("@/components/charts/EquityChart", () => ({
  EquityChart: (props: Record<string, unknown>) => {
    chartProps.equity.push(props);
    return <div data-testid="equity" />;
  },
}));

vi.mock("@/lib/stream", () => ({
  getStreamClient: () => ({
    on: () => () => {},
    replayStart: vi.fn(),
    replayPause: vi.fn(),
    replayResume: vi.fn(),
    replayStep: vi.fn(),
    replaySpeed: vi.fn(),
    replayStop: vi.fn(),
  }),
}));

const STRATEGIES = [
  { id: "sma_cross", params: [{ name: "fast", type: "int", default: 5 }, { name: "slow", type: "int", default: 20 }] },
  // Not in any list the page could hardcode: it can only come from the endpoint.
  { id: "vwap_fade_x", params: [{ name: "band", type: "float", default: 1.5 }] },
];

const ENTRY = 1790141400; // 23 Sep 2026 11:00 IST
const trips = [
  {
    instrument: "NSE:RELIANCE", entry_time: ENTRY, exit_time: ENTRY + 14100, side: "LONG", qty: 98,
    entry_price: 1010.51, exit_price: 999.5, gross_pnl: -1078.98, return_pct: -1.0895, holding_minutes: 235, exit_reason: "stop",
  },
  {
    instrument: "NSE:RELIANCE", entry_time: ENTRY + 86400, exit_time: ENTRY + 86400 + 600, side: "SHORT", qty: 50,
    entry_price: 1000, exit_price: 990, gross_pnl: 500, return_pct: 1, holding_minutes: 10, exit_reason: "target",
  },
];

const completed = {
  run_id: "run-42", status: "completed", mode: "backtested", fill_model: "simulated", source: "datalake", bars_used: 69,
  metrics: { total_return: 0.0406, win_rate: null, sharpe: 1.2, num_trades: 4, num_round_trips: 2 },
  equity_curve: [
    { time: String(ENTRY), equity: 100000, drawdown: 0 },
    { time: String(ENTRY + 300), equity: 99000, drawdown: -0.01 },
  ],
  benchmark_curve: [
    { time: String(ENTRY), equity: 100000, drawdown: 0 },
    { time: String(ENTRY + 300), equity: 100100, drawdown: 0 },
  ],
  trade_markers: [
    { time: String(ENTRY), code: "", side: "BUY", price: 1010.5, qty: 98, reason: "breakout_up", stop: 1006.4, target: 1017.2 },
    { time: String(ENTRY + 14100), code: "", side: "SELL", price: 999.5, qty: 98, reason: "", stop: 1006.4, target: 1017.2 },
  ],
  round_trips: trips,
  drawdown_episodes: {
    basis: "equity_curve", duration_unit: "bars", recovery_rtol: 0, available: true, reason: null, total: 1,
    items: [{ depth: 0.0116, peak: ENTRY - 300, trough: ENTRY + 14100, recovery: null, duration_bars: 48 }],
    current: null,
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  chartProps.candle.length = 0;
  chartProps.equity.length = 0;
  apiMock.getBacktestStrategies.mockResolvedValue(STRATEGIES);
  apiMock.getIndicatorCatalogue.mockResolvedValue([
    { id: "vwap", name: "VWAP", placement: "overlay" },
    { id: "rsi", name: "RSI", placement: "pane" },
  ]);
  apiMock.computeIndicator.mockResolvedValue({ "vwap.vwap": [{ time: String(ENTRY), value: 1005 }] });
  apiMock.getChartHistory.mockResolvedValue({
    source: "datalake",
    bars: [{ time: ENTRY, open: 1, high: 2, low: 0.5, close: 1.5, volume: 10 }],
  });
  apiMock.submitRun.mockResolvedValue({ run_id: "run-42", status: "running", mode: "backtested", fill_model: "simulated", spec_hash: "h" });
  apiMock.getRun.mockResolvedValue(completed);
});

async function renderReady() {
  render(<BacktestingLab />);
  await screen.findByRole("option", { name: "vwap_fade_x" });
}

async function runIt() {
  await renderReady();
  fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
  await waitFor(() => expect(apiMock.getRun).toHaveBeenCalled());
}

describe("BacktestingLab setup", () => {
  it("starts on intraday 5m with a 15:00 square-off", async () => {
    await renderReady();
    expect(screen.getByLabelText("Style")).toHaveValue("intraday");
    expect(screen.getByLabelText("Interval")).toHaveValue("5m");
    expect(screen.getByText(/15:00 IST/)).toBeInTheDocument();
  });

  it("choosing Swing sets a daily interval and drops the square-off", async () => {
    await renderReady();
    fireEvent.change(screen.getByLabelText("Style"), { target: { value: "swing" } });
    expect(screen.getByLabelText("Interval")).toHaveValue("D");
    expect(screen.queryByText(/15:00 IST/)).not.toBeInTheDocument();
  });

  it("lists strategies and their parameters from the strategies endpoint", async () => {
    await renderReady();
    expect(screen.getByLabelText("fast")).toHaveValue(5);
    fireEvent.change(screen.getByLabelText("Strategy"), { target: { value: "vwap_fade_x" } });
    expect(screen.getByLabelText("band")).toHaveValue(1.5);
    expect(screen.queryByLabelText("fast")).not.toBeInTheDocument();
  });

  it("submits the body planFor builds", async () => {
    await runIt();
    const body = apiMock.submitRun.mock.calls[0][0];
    expect(body.interval).toBe("5m");
    expect(body.window_days).toBe(7);
    expect(body.universe).toEqual(["NSE:RELIANCE"]);
    expect(body.strategy).toEqual({ id: "sma_cross", params: { fast: 5, slow: 20, square_off_time: "15:00" } });
    expect(typeof body.from).toBe("number");
    expect(typeof body.to).toBe("number");
    expect(body.to).toBeGreaterThan(body.from);
    expect(body.sizing).toEqual({});
    expect("risk" in body).toBe(false);
  });
});

describe("BacktestingLab results", () => {
  it("renders grouped server metrics, null as a dash, and the status line", async () => {
    await runIt();
    expect(await screen.findByText("+4.06%")).toBeInTheDocument();
    expect(screen.getByText("Win Rate").nextElementSibling).toHaveTextContent(/^—$/);
    expect(screen.getByRole("heading", { name: "Returns" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Costs" })).toBeInTheDocument();
    const status = screen.getByTestId("lab-status");
    expect(status).toHaveTextContent("run-42");
    expect(status).toHaveTextContent("completed");
    expect(status).toHaveTextContent("bars used 69");
    expect(status).toHaveTextContent("source datalake");
    expect(status).toHaveTextContent("fill model simulated");
  });

  it("shows the server message for a failed run", async () => {
    apiMock.getRun.mockResolvedValue({ run_id: "run-9", status: "failed", error: { code: "run_failed", message: "no bars in window" } });
    await runIt();
    expect(await screen.findByRole("alert")).toHaveTextContent("no bars in window");
  });

  it("chart tab draws run bars, markers, entry levels and server indicators only", async () => {
    await runIt();
    await screen.findByText("+4.06%");
    await waitFor(() => expect(apiMock.getChartHistory).toHaveBeenCalled());
    const [sym, params] = apiMock.getChartHistory.mock.calls[0];
    const body = apiMock.submitRun.mock.calls[0][0];
    expect(sym).toBe("NSE:RELIANCE");
    expect(params).toEqual({ interval: "5m", from: body.from, to: body.to });

    fireEvent.click(screen.getByRole("checkbox", { name: "VWAP" }));
    expect(screen.queryByRole("checkbox", { name: "RSI" })).not.toBeInTheDocument();
    await waitFor(() => expect(apiMock.computeIndicator).toHaveBeenCalledWith(
      expect.objectContaining({ id: "vwap", symbol: "RELIANCE", interval: "5m", from: body.from, to: body.to }),
      expect.anything(),
    ));
    await waitFor(() => expect(chartProps.candle.at(-1)?.indicators).toEqual({ "vwap.vwap": [{ time: String(ENTRY), value: 1005 }] }));
    const last = chartProps.candle.at(-1)!;
    expect(last.serverIndicatorsOnly).toBe(true);
    expect(last.data).toEqual([{ time: String(ENTRY), open: 1, high: 2, low: 0.5, close: 1.5, volume: 10 }]);
    expect(last.markers).toBe(completed.trade_markers);
    // Levels come from entry fills only (round-trip entries), in the bars' own epoch-second basis.
    expect(last.levels).toEqual([{ time: ENTRY, stop: 1006.4, target: 1017.2 }]);
  });

  it("equity tab passes the benchmark and shows equity-curve drawdowns with formatted times", async () => {
    await runIt();
    fireEvent.click(await screen.findByRole("tab", { name: "Equity" }));
    const props = chartProps.equity.at(-1)!;
    expect((props.benchmark as unknown[]).length).toBe(2);
    expect(screen.getByText("Drawdown periods")).toBeInTheDocument();
    expect(screen.queryByText(/Constant-weight return model/)).not.toBeInTheDocument();
    expect(screen.queryByText(String(ENTRY - 300))).not.toBeInTheDocument();
    expect(screen.getAllByText(/23 Sept? 2026, 10:55/).length).toBeGreaterThan(0);
  });

  it("trades tab lists round trips with exit reasons and opens the trip's day", async () => {
    await runIt();
    fireEvent.click(await screen.findByRole("tab", { name: "Trades" }));
    expect(screen.getByText("P&L is before fees")).toBeInTheDocument();
    const table = screen.getByRole("table", { name: "Round trips" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("stop")).toBeInTheDocument();
    expect(within(rows[1]).getByText("target")).toBeInTheDocument();
    fireEvent.click(rows[1]);
    expect(screen.getByTestId("lab-selected-day")).toHaveTextContent("2026-09-24");
  });
});

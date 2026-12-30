import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

const stream = vi.hoisted(() => ({
  listeners: new Set<(e: { type: string; payload: Record<string, unknown> }) => void>(),
  client: {
    status: "live",
    on: vi.fn(),
    onStatus: vi.fn(() => () => {}),
    replayStart: vi.fn(),
    replayPause: vi.fn(),
    replayResume: vi.fn(),
    replayStep: vi.fn(),
    replaySpeed: vi.fn(),
    replayStop: vi.fn(),
  },
}));
vi.mock("@/lib/stream", () => ({ getStreamClient: () => stream.client }));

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
  // Re-entered on the bar the first trip exited on: same timestamp, other side.
  {
    instrument: "NSE:RELIANCE", entry_time: ENTRY + 14100, exit_time: ENTRY + 14700, side: "LONG", qty: 50,
    entry_price: 1000, exit_price: 1010, gross_pnl: 500, return_pct: 1, holding_minutes: 10, exit_reason: "target",
  },
];
const OPEN = ENTRY + 86400; // an entry no round trip has closed: the position is open at the end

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
    { time: String(ENTRY + 14100), code: "", side: "BUY", price: 1000, qty: 50, reason: "breakout_up", stop: 995, target: 1010 },
    { time: String(ENTRY + 14700), code: "", side: "SELL", price: 1010, qty: 50, reason: "", stop: 995, target: 1010 },
    { time: String(OPEN - 300), code: "", side: "BUY", price: 1001, qty: 40, reason: "", rejected: true, stop: 990, target: 1020 },
    { time: String(OPEN), code: "", side: "BUY", price: 1002, qty: 40, reason: "breakout_up", stop: 996, target: 1030 },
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
  stream.listeners.clear();
  stream.client.on.mockImplementation((l) => {
    stream.listeners.add(l);
    return () => stream.listeners.delete(l);
  });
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
    const tradesSection = screen.getByRole("heading", { name: "Trades" }).parentElement!;
    expect(within(tradesSection).getByText("Win Rate").nextElementSibling).toHaveTextContent(/^—$/);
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
    // A rejected order never filled: it is not drawn as a fill (it would read "BUY @ 0").
    expect(last.markers).toEqual(completed.trade_markers.filter((m) => !m.rejected));
    expect(last.markers).toHaveLength(5);
    // Entry fills only, matched on (time, side); closed trips end at their exit, the open position runs on; rejected fills draw nothing.
    expect(last.levels).toEqual([
      { time: ENTRY, stop: 1006.4, target: 1017.2, until: ENTRY + 14100 },
      { time: ENTRY + 14100, stop: 995, target: 1010, until: ENTRY + 14700 },
      { time: OPEN, stop: 996, target: 1030 },
    ]);
  });

  it("equity tab passes the benchmark and shows equity-curve drawdowns with formatted times", async () => {
    await runIt();
    fireEvent.click(await screen.findByRole("tab", { name: "Equity" }));
    const props = chartProps.equity.at(-1)!;
    expect((props.benchmark as unknown[]).length).toBe(2);
    // A page re-render must not hand the chart new arrays (it would rebuild and drop the user's zoom).
    fireEvent.change(screen.getByLabelText("Symbol"), { target: { value: "TCS" } });
    const again = chartProps.equity.at(-1)!;
    expect(again).not.toBe(props);
    expect(again.data).toBe(props.data);
    expect(again.benchmark).toBe(props.benchmark);
    expect(screen.getByText("Drawdown periods")).toBeInTheDocument();
    expect(screen.queryByText(/Constant-weight return model/)).not.toBeInTheDocument();
    expect(screen.queryByText(String(ENTRY - 300))).not.toBeInTheDocument();
    expect(screen.getAllByText(/23 Sept? 2026, 10:55/).length).toBeGreaterThan(0);
  });

  it("trades tab lists round trips with exit reasons and opens the trip's day", async () => {
    await runIt();
    fireEvent.click(await screen.findByRole("tab", { name: "Trades" }));
    expect(screen.getByText("P&L is net of fees")).toBeInTheDocument();
    const table = screen.getByRole("table", { name: "Round trips" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("stop")).toBeInTheDocument();
    expect(within(rows[1]).getByText("target")).toBeInTheDocument();
    fireEvent.click(rows[1]);
    expect(screen.getByTestId("lab-selected-day")).toHaveTextContent("2026-09-23");
    // ...and opens it in the Replay tab
    expect(screen.getByRole("tab", { name: "Replay" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByLabelText("Day")).toHaveValue("2026-09-23");
  });

  it("trades tab renders net_pnl when fees flip a gross winner into a net loss", async () => {
    apiMock.getRun.mockResolvedValue({
      ...completed,
      round_trips: [
        {
          instrument: "NSE:RELIANCE", entry_time: ENTRY, exit_time: ENTRY + 600, side: "LONG", qty: 10,
          entry_price: 100, exit_price: 102, gross_pnl: 20, costs: 30, net_pnl: -10,
          return_pct: -1, holding_minutes: 10, exit_reason: "target",
        },
      ],
    });
    await runIt();
    fireEvent.click(await screen.findByRole("tab", { name: "Trades" }));
    const table = screen.getByRole("table", { name: "Round trips" });
    const [row] = within(table).getAllByRole("row").slice(1);
    const pnlCell = within(row).getByText("-₹10.00");
    expect(pnlCell).toBeInTheDocument();
    expect(pnlCell).toHaveClass("text-danger");
    expect(within(row).queryByText("₹20.00")).not.toBeInTheDocument();
  });

  it("has no bare replay buttons outside the Replay tab", async () => {
    await runIt();
    await screen.findByRole("tab", { name: "Replay" });
    expect(screen.queryByText("Replay clock")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Start replay|Stop replay/ })).not.toBeInTheDocument();
  });

  it("a replay error stays in the Replay tab; the Chart tab still draws", async () => {
    await runIt();
    fireEvent.click(await screen.findByRole("tab", { name: "Replay" }));
    fireEvent.click(await screen.findByRole("button", { name: "Play" }));
    expect(stream.client.replayStart).toHaveBeenCalledWith(expect.objectContaining({ instrument: "NSE:RELIANCE", interval: "5m" }));
    act(() => { for (const l of stream.listeners) l({ type: "replay-error", payload: { type: "replay-error", message: "no datalake history" } }); });
    expect(screen.getByRole("alert")).toHaveTextContent("The replay stopped: no datalake history");
    fireEvent.click(screen.getByRole("tab", { name: "Chart" }));
    expect(screen.getByTestId("candles")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("starting a new run stops the replay", async () => {
    await runIt();
    fireEvent.click(await screen.findByRole("tab", { name: "Replay" }));
    fireEvent.click(await screen.findByRole("button", { name: "Play" }));
    act(() => { for (const l of stream.listeners) l({ type: "replay-started", payload: { type: "replay-started", run_id: "r1", instrument: "NSE:RELIANCE", interval: "5m", start_time: ENTRY, wall_seconds_per_bar: 0.1 } }); });
    expect(stream.client.replayStop).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    expect(stream.client.replayStop).toHaveBeenCalledTimes(1);
  });
});

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

describe("BacktestingLab run lifecycle", () => {
  it("a late response for a superseded run does not replace the newer run or stop its polling", async () => {
    const lateA = deferred<unknown>();
    apiMock.submitRun
      .mockResolvedValueOnce({ run_id: "run-A", status: "running", mode: "backtested", fill_model: "simulated", spec_hash: "a" })
      .mockResolvedValueOnce({ run_id: "run-B", status: "running", mode: "backtested", fill_model: "simulated", spec_hash: "b" });
    apiMock.getRun.mockImplementation((id: string) => (id === "run-A" ? lateA.promise : Promise.resolve({ ...completed, run_id: "run-B" })));
    await renderReady();
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    await waitFor(() => expect(apiMock.getRun).toHaveBeenCalledWith("run-A"));
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    await waitFor(() => expect(screen.getByTestId("lab-status")).toHaveTextContent("run-B · completed"));
    await act(async () => { lateA.resolve({ ...completed, run_id: "run-A", metrics: { total_return: 0.5 } }); });
    expect(screen.getByTestId("lab-status")).toHaveTextContent("run-B");
    expect(screen.queryByText("+50.00%")).not.toBeInTheDocument();
  });

  it("does not poll after unmount, whether the submit or a poll was in flight", async () => {
    const submit = deferred<unknown>();
    apiMock.submitRun.mockReturnValueOnce(submit.promise);
    const first = render(<BacktestingLab />);
    await screen.findByRole("option", { name: "vwap_fade_x" });
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    first.unmount();
    await act(async () => { submit.resolve({ run_id: "run-X", status: "running", mode: "backtested", fill_model: "simulated", spec_hash: "x" }); });
    expect(apiMock.getRun).not.toHaveBeenCalled();

    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      apiMock.getRun.mockResolvedValue({ run_id: "run-42", status: "running" });
      const second = render(<BacktestingLab />);
      await screen.findByRole("option", { name: "vwap_fade_x" });
      fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
      await waitFor(() => expect(apiMock.getRun).toHaveBeenCalledTimes(1));
      await act(async () => { vi.advanceTimersByTime(1000); });
      await waitFor(() => expect(apiMock.getRun).toHaveBeenCalledTimes(2));
      second.unmount();
      await act(async () => { vi.advanceTimersByTime(5000); });
      expect(apiMock.getRun).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("BacktestingLab form checks", () => {
  it("sends the picked IST days as 00:00:00 and 23:59:59 IST", async () => {
    await renderReady();
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-09-01" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-09-05" } });
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    await waitFor(() => expect(apiMock.submitRun).toHaveBeenCalled());
    const body = apiMock.submitRun.mock.calls[0][0];
    expect(body.from).toBe(Date.parse("2026-09-01T00:00:00+05:30") / 1000);
    expect(body.to).toBe(Date.parse("2026-09-05T23:59:59+05:30") / 1000);
  });

  it("shows the server's message when the plan is rejected (422)", async () => {
    apiMock.submitRun.mockRejectedValueOnce(new Error("unknown strategy 'x'; one of ['sma_cross']"));
    await renderReady();
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("unknown strategy 'x'");
    expect(apiMock.getRun).not.toHaveBeenCalled();
  });

  it("uses a translated fallback when the failure carries no message", async () => {
    apiMock.submitRun.mockRejectedValueOnce({});
    await renderReady();
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Run submission failed");
  });

  it("refuses a capital that is not a positive number", async () => {
    await renderReady();
    fireEvent.change(screen.getByLabelText("Initial capital"), { target: { value: "1,00,000x" } });
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    expect(await screen.findByText("Enter a positive amount.")).toBeInTheDocument();
    expect(screen.getByLabelText("Initial capital")).toHaveAttribute("aria-invalid", "true");
    expect(apiMock.submitRun).not.toHaveBeenCalled();
  });

  it("sends the risk, sizing and stop-price inputs", async () => {
    await renderReady();
    fireEvent.change(screen.getByLabelText("Risk per trade (%)"), { target: { value: "1" } });
    fireEvent.change(screen.getByLabelText("Maximum order value (₹)"), { target: { value: "50000" } });
    fireEvent.change(screen.getByLabelText("Maximum daily loss (₹)"), { target: { value: "2000" } });
    fireEvent.change(screen.getByLabelText("Stop price"), { target: { value: "stress" } });
    expect(screen.getByRole("option", { name: "Worst price of the bar" })).toHaveValue("stress");
    expect(screen.getByRole("option", { name: "Realistic" })).toHaveValue("simulated");
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    await waitFor(() => expect(apiMock.submitRun).toHaveBeenCalled());
    const body = apiMock.submitRun.mock.calls[0][0];
    expect(body.sizing).toEqual({ risk_fraction: 0.01, max_order_value: 50000 });
    expect(body.risk).toEqual({ max_daily_loss_amt: 2000 });
    expect(body.fill_model).toBe("stress");
  });

  it("sends none of them when they are left blank", async () => {
    await runIt();
    const body = apiMock.submitRun.mock.calls[0][0];
    expect(body.sizing).toEqual({});
    expect("risk" in body).toBe(false);
    expect(body.fill_model).toBe("simulated");
  });

  it.each([
    ["Risk per trade (%)", "0", "Enter a percentage above 0, up to 100."],
    ["Risk per trade (%)", "101", "Enter a percentage above 0, up to 100."],
    ["Maximum order value (₹)", "-5", "Enter a positive amount."],
    ["Maximum daily loss (₹)", "lots", "Enter a positive amount."],
  ])("refuses %s of %s", async (label, value, message) => {
    await renderReady();
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByLabelText(label)).toHaveAttribute("aria-invalid", "true");
    expect(apiMock.submitRun).not.toHaveBeenCalled();
  });

  it("clears a failed indicator's error when it is unpicked", async () => {
    apiMock.computeIndicator.mockRejectedValue(new Error("vwap exploded"));
    await runIt();
    const box = await screen.findByRole("checkbox", { name: "VWAP" });
    fireEvent.click(box);
    expect(await screen.findByText(/vwap exploded/)).toBeInTheDocument();
    fireEvent.click(box);
    await waitFor(() => expect(screen.queryByText(/vwap exploded/)).not.toBeInTheDocument());
  });
});

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import i18n from "@/i18n";
import { TickLab } from "../TickLab";

const apiMock = vi.hoisted(() => ({ getTickLabDays: vi.fn(), runTickLab: vi.fn(), getChartHistory: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiMock }));
const poll = vi.hoisted(() => ({ open: false, fn: null as null | (() => Promise<void> | void), enabled: false }));
vi.mock("@/hooks/useSmartPolling", () => ({
  isNseMarketHours: () => poll.open,
  useSmartPolling: (fn: () => Promise<void> | void, _ms: number, opts: { enabled?: boolean }) => {
    poll.fn = fn;
    poll.enabled = Boolean(opts.enabled);
  },
}));
const streamMock = vi.hoisted(() => ({ on: vi.fn(), subscribeBars: vi.fn(), unsubscribeBars: vi.fn() }));
vi.mock("@/lib/stream", () => ({ getStreamClient: () => streamMock }));
vi.mock("@/components/charts/CandlestickChart", () => ({
  CandlestickChart: ({ markers }: { markers: unknown[] }) => <div data-testid="chart">{markers.length}</div>,
}));

const at = (hhmm: string) => Date.parse(`2026-12-24T${hhmm}:00+05:30`) / 1000;

beforeAll(async () => { await i18n.changeLanguage("en"); });
beforeEach(() => {
  vi.resetAllMocks();
  poll.open = false;
  streamMock.on.mockReturnValue(() => {});
  apiMock.getTickLabDays.mockResolvedValue(["2026-12-23", "2026-12-24"]);
  apiMock.getChartHistory.mockResolvedValue({ source: "datalake", bars: [{ time: at("09:45"), open: 1, high: 1, low: 1, close: 1, volume: 1 }] });
});

async function run() {
  render(<TickLab />);
  await screen.findByRole("option", { name: "2026-12-24" });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
}

it("runs the latest day and shows picks, fills and rejected orders", async () => {
  apiMock.runTickLab.mockResolvedValue({
    day: "2026-12-24", trades: 1, fees: 20, pnl: -150, pnl_pct: -0.015, timeline: [],
    picks: [{
      rank: 1, symbol: "CGCL", instrument: "NSE:CGCL", score: 4.2, pre_ret_pct: 2.1, or_width_pct: 2, gap_pct: 0.5,
      scan_price: 200, trades: 1, fees: 20, pnl: -150, timeline: [],
      fills: [{ time: at("09:46"), side: "BUY", price: 201.5, qty: 100, fee: 20, reason: "entry" }],
      rejected: [{ time: at("10:00"), side: "SELL", qty: 100, reason: "no cash" }],
    }],
  });
  await run();

  const card = await screen.findByRole("region", { name: "CGCL" });
  expect(apiMock.runTickLab).toHaveBeenCalledWith({
    day: "2026-12-24", top_k: 3, capital: 1000000, slippage_bps: 5, flip: false, scan_time: "09:45",
  });
  const fills = within(card).getByRole("table", { name: "Fills for CGCL" });
  expect(fills).toHaveTextContent("09:46");
  expect(fills).toHaveTextContent("201.50");
  expect(within(card).getByRole("table", { name: "Rejected orders for CGCL" })).toHaveTextContent("no cash");
  expect(await within(card).findByTestId("chart")).toHaveTextContent("1");
  expect(screen.getByRole("region", { name: "Run summary" })).toHaveTextContent("-0.015%");
});

it("shows the server's refusal", async () => {
  apiMock.runTickLab.mockRejectedValue(new Error("day is not stored"));
  await run();
  expect(await screen.findByRole("alert")).toHaveTextContent("day is not stored");
});

it("reruns every minute and streams the charts while today's session is open", async () => {
  const today = new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
  poll.open = true;
  apiMock.getTickLabDays.mockResolvedValue([today]);
  apiMock.runTickLab.mockResolvedValue({
    day: today, trades: 0, fees: 0, pnl: 0, pnl_pct: 0, timeline: [],
    picks: [{
      rank: 1, symbol: "CGCL", instrument: "NSE:CGCL", score: 4.2, pre_ret_pct: 2.1, or_width_pct: 2, gap_pct: 0.5,
      scan_price: 200, trades: 0, fees: 0, pnl: 0, fills: [], rejected: [], timeline: [],
    }],
  });
  render(<TickLab />);
  await screen.findByRole("option", { name: today });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));

  await screen.findByText(/reruns every minute/);
  expect(poll.enabled).toBe(true);
  expect(streamMock.subscribeBars).toHaveBeenCalledWith([{ instrument: "NSE:CGCL", interval: "1m" }]);
  await act(async () => { await poll.fn?.(); });
  expect(apiMock.runTickLab).toHaveBeenCalledTimes(2);
  expect(apiMock.getChartHistory).toHaveBeenCalledTimes(2);
});

it("does not rerun a past day", async () => {
  poll.open = true;
  apiMock.runTickLab.mockResolvedValue({ day: "2026-12-24", trades: 0, fees: 0, pnl: 0, pnl_pct: 0, timeline: [], picks: [] });
  await run();
  await screen.findByRole("region", { name: "Run summary" });
  expect(poll.enabled).toBe(false);
});

it("sends the stop, target and per tick switch together", async () => {
  apiMock.runTickLab.mockResolvedValue({ day: "2026-12-24", trades: 0, fees: 0, pnl: 0, pnl_pct: 0, timeline: [], picks: [] });
  render(<TickLab />);
  await screen.findByRole("option", { name: "2026-12-24" });
  fireEvent.change(screen.getByLabelText("Stop %"), { target: { value: "1" } });
  fireEvent.change(screen.getByLabelText("Target %"), { target: { value: "2" } });
  fireEvent.click(screen.getByLabelText("Check exits per tick"));
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByRole("region", { name: "Run summary" });
  expect(apiMock.runTickLab).toHaveBeenCalledWith(expect.objectContaining({ stop_pct: 1, target_pct: 2, tick_exits: true }));
});

it("replays a run: seeking back shows only what had happened by then", async () => {
  apiMock.runTickLab.mockResolvedValue({
    day: "2026-12-24", trades: 1, fees: 40, pnl: 500, pnl_pct: 0.05,
    timeline: [{ time: at("09:45"), pnl: 0 }, { time: at("09:46"), pnl: -20 }, { time: at("09:47"), pnl: 500 }],
    picks: [{
      rank: 1, symbol: "CGCL", instrument: "NSE:CGCL", score: 4.2, pre_ret_pct: 2.1, or_width_pct: 2, gap_pct: 0.5,
      scan_price: 200, trades: 1, fees: 40, pnl: 500,
      fills: [
        { time: at("09:46"), side: "BUY", price: 201.5, qty: 100, fee: 20, reason: "entry" },
        { time: at("09:47"), side: "SELL", price: 207, qty: 100, fee: 20, reason: "flip_exit" },
      ],
      rejected: [],
      timeline: [{ time: at("09:45"), pnl: 0, position: 0 }, { time: at("09:46"), pnl: -20, position: 100 }, { time: at("09:47"), pnl: 500, position: 0 }],
    }],
  });
  await run();
  const card = await screen.findByRole("region", { name: "CGCL" });
  expect(within(card).getByRole("table", { name: "Fills for CGCL" })).toHaveTextContent("207.00");

  fireEvent.change(screen.getByLabelText("Replay time"), { target: { value: "1" } });
  const fills = within(card).getByRole("table", { name: "Fills for CGCL" });
  expect(fills).toHaveTextContent("201.50");
  expect(fills).not.toHaveTextContent("207.00");
  expect(card).toHaveTextContent("Position 100");
  expect(screen.getByRole("region", { name: "Run summary" })).toHaveTextContent("P&L at 09:46");

  fireEvent.click(screen.getByRole("button", { name: "End" }));
  expect(within(card).getByRole("table", { name: "Fills for CGCL" })).toHaveTextContent("207.00");
});

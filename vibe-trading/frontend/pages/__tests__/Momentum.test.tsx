import { fireEvent, render, screen, within } from "@testing-library/react";
import i18n from "@/i18n";
import { Momentum } from "../Momentum";

const apiMock = vi.hoisted(() => ({
  getTickLabDays: vi.fn(), runTickLab: vi.fn(), getChartHistory: vi.fn(),
  getTickLabPaper: vi.fn(), startTickLabPaper: vi.fn(), stopTickLabPaper: vi.fn(),
}));
const IDLE = { status: "idle", message: "", started_at: null, params: null, run: null };
const EMPTY_RUN = { day: "2026-12-24", trades: 0, fees: 0, pnl: 0, pnl_pct: 0, timeline: [], picks: [] };
vi.mock("@/lib/api", () => ({ api: apiMock }));
vi.mock("@/hooks/useSmartPolling", () => ({ isNseMarketHours: () => false, useSmartPolling: () => {} }));
vi.mock("@/lib/stream", () => ({ getStreamClient: () => ({ on: () => () => {}, subscribeBars: () => {}, unsubscribeBars: () => {} }) }));
vi.mock("@/components/charts/CandlestickChart", () => ({ CandlestickChart: () => <div /> }));

beforeAll(async () => { await i18n.changeLanguage("en"); });
beforeEach(() => {
  vi.resetAllMocks();
  apiMock.getTickLabDays.mockResolvedValue(["2026-12-24"]);
  apiMock.getTickLabPaper.mockResolvedValue(IDLE);
});

const MOMENTUM = { top_k: 3, capital: 1000000, slippage_bps: 5, flip: false, strategy: "momentum_flag", tick_exits: true };

it("states the rules and always trades with the momentum strategy", async () => {
  apiMock.runTickLab.mockResolvedValue(EMPTY_RUN);
  render(<Momentum />);
  await screen.findByRole("option", { name: "2026-12-24" });

  expect(screen.getByRole("heading", { name: "Momentum Auto-Trader" })).toBeInTheDocument();
  expect(screen.getByRole("region", { name: "Rules" })).toHaveTextContent("twice their usual volume");
  expect(screen.getByRole("region", { name: "Rules" })).toHaveTextContent("These rules lost money");
  // The strategy is fixed, and it sets its own stop and target.
  for (const name of ["Strategy", "Stop %", "Target %"]) expect(screen.queryByLabelText(name)).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Test on this day" }));
  await screen.findByText("No stocks were picked for this day.");
  expect(apiMock.runTickLab).toHaveBeenCalledWith({ day: "2026-12-24", scan_time: "09:45", ...MOMENTUM });
});

it("starts today's paper session with the momentum strategy", async () => {
  apiMock.startTickLabPaper.mockResolvedValue({ ...IDLE, status: "waiting_for_scan", message: "Picks stocks at 09:45.", params: MOMENTUM });
  render(<Momentum />);
  await screen.findByRole("option", { name: "2026-12-24" });

  fireEvent.click(screen.getByRole("button", { name: "Start paper trading today" }));
  expect(await screen.findByRole("status", { name: "Paper session" })).toHaveTextContent("Picks stocks at 09:45.");
  expect(apiMock.startTickLabPaper).toHaveBeenCalledWith(MOMENTUM);
});

it("says so when the running paper session trades another strategy", async () => {
  apiMock.getTickLabPaper.mockResolvedValue({ ...IDLE, status: "running", message: "Paper trading from 10:01.", params: { ...MOMENTUM, strategy: "halftrend" } });
  render(<Momentum />);

  expect(await screen.findByRole("status", { name: "Paper session" }))
    .toHaveTextContent("This session was started in Tick Lab with another strategy (halftrend).");
});

it("shows what each pick was ranked on: the float traded and a fresh headline", async () => {
  const pick = {
    rank: 1, symbol: "DIXON", instrument: "NSE:DIXON", score: 4.2, pre_ret_pct: 2.1, or_width_pct: 2, gap_pct: 0.5,
    scan_price: 200, trades: 0, fees: 0, pnl: 0, timeline: [], fills: [], rejected: [],
  };
  apiMock.getChartHistory.mockResolvedValue({ source: "datalake", bars: [] });
  apiMock.runTickLab.mockResolvedValue({
    ...EMPTY_RUN,
    picks: [
      { ...pick, float_traded_pct: 1.234, news: "Dixon wins a large order" },
      { ...pick, rank: 2, symbol: "MMTC", instrument: "NSE:MMTC", float_traded_pct: null, news: null },
    ],
  });
  render(<Momentum />);
  await screen.findByRole("option", { name: "2026-12-24" });
  fireEvent.click(screen.getByRole("button", { name: "Test on this day" }));

  const rows = within(await screen.findByRole("table", { name: "Picks" })).getAllByRole("row");
  expect(rows[0]).toHaveTextContent("Float traded %");
  expect(rows[0]).toHaveTextContent("News since last close");
  expect(rows[1]).toHaveTextContent("1.23%");
  expect(rows[1]).toHaveTextContent("Dixon wins a large order");
  expect(rows[2]).toHaveTextContent("MMTC");
  expect(rows[2]).not.toHaveTextContent("%—%");
});

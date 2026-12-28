import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n from "@/i18n";
import { OrderFlow } from "../OrderFlow";

const apiMock = vi.hoisted(() => ({ watchOrderFlow: vi.fn(), unwatchOrderFlow: vi.fn(), getOrderFlow: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiMock }));
const poll = vi.hoisted(() => ({ fn: null as null | (() => Promise<void> | void), enabled: false }));
vi.mock("@/hooks/useSmartPolling", () => ({
  useSmartPolling: (fn: () => Promise<void> | void, _ms: number, opts: { enabled?: boolean }) => {
    poll.fn = fn;
    poll.enabled = Boolean(opts.enabled);
  },
}));

const T = Date.parse("2026-12-24T10:00:00+05:30") / 1000;
const SNAP = {
  instrument: "NSE:RELIANCE", demo: false, status: "live", message: "", tick_size: 0.05, depth_levels: 1, last_quote_age_s: 0,
  columns: [{ t: T, last: 100, best_bid: 99.95, best_ask: 100.05, vwap: 100, cvd: 5, vol: 5, bids: [[99.95, 300]], asks: [[100.05, 400]] }],
  trades: [{ seq: 1, t: T, price: 100.05, size: 750, side: "buy" }],
  ladder: { bids: [[99.95, 300]], asks: [[100.05, 400]] }, profile: [[100.05, 750, 0]], poc: 100.05, walls: [],
  stats: { trades_per_s: 0.5, avg_trade: 750, buy_60s: 750, sell_60s: 0, delta_60s: 750 },
};

// jsdom has no canvas: a stand-in context lets the drawing code run.
const drawn = vi.fn();
const ctx = new Proxy({} as Record<string | symbol, unknown>, {
  get: (target, key) => (key === "measureText" ? () => ({ width: 0 }) : key === "fillText" ? drawn : (target[key] ??= () => {})),
});

beforeAll(async () => {
  await i18n.changeLanguage("en");
  HTMLCanvasElement.prototype.getContext = (() => ctx) as unknown as HTMLCanvasElement["getContext"];
});
beforeEach(() => {
  vi.resetAllMocks();
  apiMock.watchOrderFlow.mockResolvedValue({ watching: [] });
  apiMock.unwatchOrderFlow.mockResolvedValue({ watching: [] });
  apiMock.getOrderFlow.mockResolvedValue(SNAP);
});

const start = () => fireEvent.click(screen.getByRole("button", { name: "Start" }));

it("watches, loads a snapshot, polls from the cursors and stops", async () => {
  render(<OrderFlow />);
  start();

  expect(await screen.findByRole("table", { name: "Depth ladder" })).toHaveTextContent("99.95");
  expect(apiMock.watchOrderFlow).toHaveBeenCalledWith({ instrument: "NSE:RELIANCE", demo: false });
  expect(apiMock.getOrderFlow).toHaveBeenCalledWith("NSE:RELIANCE", { since_t: 0, since_trade: 0 });
  expect(screen.getByRole("table", { name: "Time and sales" })).toHaveTextContent("10:00:00");
  expect(screen.getByRole("region", { name: "Last 60 seconds" })).toHaveTextContent("0.50");
  expect(screen.getByRole("status", { name: "Feed status" })).toHaveTextContent("live");
  expect(poll.enabled).toBe(true);
  await waitFor(() => expect(drawn).toHaveBeenCalledWith("10:00:00", expect.any(Number), expect.any(Number)));

  await act(async () => { await poll.fn?.(); });
  expect(apiMock.getOrderFlow).toHaveBeenLastCalledWith("NSE:RELIANCE", { since_t: T, since_trade: 1 });

  fireEvent.click(screen.getByRole("button", { name: "Stop" }));
  expect(apiMock.unwatchOrderFlow).toHaveBeenCalledWith("NSE:RELIANCE");
  expect(poll.enabled).toBe(false);
});

it("shows the server's refusal", async () => {
  apiMock.watchOrderFlow.mockRejectedValue(new Error("no live market feed"));
  render(<OrderFlow />);
  start();
  expect(await screen.findByRole("alert")).toHaveTextContent("no live market feed");
  expect(apiMock.getOrderFlow).not.toHaveBeenCalled();
});

it("labels demo data and unwatches when the page is left", async () => {
  apiMock.getOrderFlow.mockResolvedValue({ ...SNAP, demo: true });
  const { unmount } = render(<OrderFlow />);
  fireEvent.click(screen.getByLabelText("Demo data"));
  expect(screen.getByText("Demo data, not the market")).toBeVisible();
  start();
  await screen.findByRole("table", { name: "Depth ladder" });
  expect(apiMock.watchOrderFlow).toHaveBeenCalledWith({ instrument: "NSE:RELIANCE", demo: true });
  expect(screen.getByRole("status", { name: "Feed status" })).toHaveTextContent("demo");
  unmount();
  expect(apiMock.unwatchOrderFlow).toHaveBeenCalledWith("NSE:RELIANCE");
});

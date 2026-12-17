import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { BrainLab } from "../BrainLab";
import { CYCLES, RUN, SUMMARY, TRIED } from "@/components/brain/__tests__/fixtures";

const apiMock = vi.hoisted(() => ({
  getBrainRuns: vi.fn(),
  getBrainRun: vi.fn(),
  getBrainCycles: vi.fn(),
  getBrainTried: vi.fn(),
  getChartHistory: vi.fn(),
}));
const replayProps = vi.hoisted(() => [] as Array<Record<string, unknown>>);

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

vi.mock("@/components/backtest/ReplayPanel", () => ({
  ReplayPanel: (props: Record<string, unknown>) => {
    replayProps.push(props);
    return <div data-testid="replay" />;
  },
}));

beforeEach(() => {
  vi.clearAllMocks();
  replayProps.length = 0;
  apiMock.getBrainRuns.mockResolvedValue({ runs: [SUMMARY] });
  apiMock.getBrainRun.mockResolvedValue(RUN);
  apiMock.getBrainCycles.mockResolvedValue({ cycles: CYCLES });
  apiMock.getBrainTried.mockResolvedValue(TRIED);
  apiMock.getChartHistory.mockResolvedValue({ source: "datalake", bars: [{ time: 1743911100, open: 1, high: 2, low: 0.5, close: 1.5, volume: 10 }] });
});

async function renderReady() {
  render(<BrainLab />);
  await screen.findByRole("region", { name: "Action" });
}

it("shows the three constraint pills read-only: ₹10,00,000, 20%, fees + slippage on", async () => {
  await renderReady();
  const pills = screen.getByRole("group", { name: /constraints/i });
  expect(within(pills).getByText("₹10,00,000")).toBeInTheDocument();
  expect(within(pills).getByText("20%")).toBeInTheDocument();
  expect(within(pills).getByText("fees + slippage on")).toBeInTheDocument();
  expect(within(pills).queryAllByRole("button")).toHaveLength(0);
  expect(within(pills).queryAllByRole("textbox")).toHaveLength(0);
  expect(within(pills).queryAllByRole("spinbutton")).toHaveLength(0);
});

it("disables the options profiles and says the lake has no options data", async () => {
  await renderReady();
  expect(screen.getByRole("button", { name: /options selling/i })).toBeDisabled();
  expect(screen.getByRole("button", { name: /options buying/i })).toBeDisabled();
  expect(screen.getByText(/the lake has no options data/i)).toBeInTheDocument();
  // The open run's profile is the one shown as picked.
  expect(screen.getByRole("button", { name: "Baseline" })).toHaveAttribute("aria-pressed", "true");
});

it("version selector lists adopted versions; compare shows only changed fields", async () => {
  await renderReady();
  const version = screen.getByRole("combobox", { name: "Version" });
  expect(within(version).getAllByRole("option").map((o) => o.textContent)).toEqual(["v1", "v2"]);
  expect(version).toHaveValue("2");
  fireEvent.change(screen.getByRole("combobox", { name: "Compare with" }), { target: { value: "1" } });

  fireEvent.click(screen.getByRole("tab", { name: "Rule diff" }));
  const table = screen.getByRole("table", { name: /changed fields/i });
  const fields = within(table).getAllByRole("rowheader").map((c) => c.textContent);
  expect(fields).toEqual(["params.fast", "vwap_side"]);
  expect(within(table).getByText("5")).toBeInTheDocument();
  expect(within(table).getByText("8")).toBeInTheDocument();
  // The raw JSON of both versions is there too.
  expect(screen.getAllByText(/"strategy_id": "sma_cross"/)).toHaveLength(2);
});

it("an empty ledger shows how to start a run with the tradex-brain command", async () => {
  apiMock.getBrainRuns.mockResolvedValue({ runs: [] });
  render(<BrainLab />);
  expect(await screen.findByText(
    "tradex-brain run --strategy sma_cross --symbols RELIANCE,TCS,INFY --from 2024-01-01 --to 2026-12-17",
  )).toBeInTheDocument();
  expect(screen.getByText(/can take a long time/i)).toBeInTheDocument();
  expect(apiMock.getBrainRun).not.toHaveBeenCalled();
});

it("action buttons are present and disabled", async () => {
  await renderReady();
  for (const name of ["Run next slice", "Final validation", "Promote"]) {
    expect(screen.getByRole("button", { name })).toBeDisabled();
  }
  for (const button of [...screen.getAllByRole("button", { name: "Test" }), ...screen.getAllByRole("button", { name: "Discard" })]) {
    expect(button).toBeDisabled();
  }
});

it("a failed fetch shows the error, not an empty page", async () => {
  apiMock.getBrainRuns.mockRejectedValue(new Error("ledger unreadable (500)"));
  render(<BrainLab />);
  expect(await screen.findByRole("alert")).toHaveTextContent("ledger unreadable (500)");
  expect(screen.queryByText(/tradex-brain run/)).toBeNull();
});

it("a failed run fetch shows the error too", async () => {
  apiMock.getBrainCycles.mockRejectedValue(new Error("unknown run"));
  render(<BrainLab />);
  expect(await screen.findByRole("alert")).toHaveTextContent("unknown run");
});

it("replay tab plays a symbol of the run over the open slice's window", async () => {
  await renderReady();
  fireEvent.click(screen.getByRole("tab", { name: "Replay" }));
  fireEvent.change(screen.getByRole("combobox", { name: "Symbol" }), { target: { value: "TCS" } });
  await waitFor(() => expect(replayProps.at(-1)?.instrument).toBe("NSE:TCS"));
  expect(replayProps.at(-1)?.interval).toBe("5m");
  // The open slice is the last cycle: 2025-04-06 .. 2025-07-10 IST.
  expect(apiMock.getChartHistory).toHaveBeenLastCalledWith(
    "NSE:TCS",
    { interval: "5m", from: 1743877800, to: 1752172199 },
    expect.any(AbortSignal),
  );
});

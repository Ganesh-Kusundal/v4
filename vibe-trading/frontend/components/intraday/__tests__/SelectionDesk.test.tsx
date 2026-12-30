import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PendingCandidates, SelectionLog } from "@/components/intraday/SelectionDesk";
import { api } from "@/lib/api";
import type { StockCandidate } from "@/lib/intradayEdge";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, getDeskSelectionLog: vi.fn() } };
});

const GATES = ["liquidity", "volatility", "restrictions", "catalyst", "technicalSetup"];

const candidate = (symbol: string, status: StockCandidate["status"], failing: string[] = []) =>
  ({
    id: symbol,
    symbol,
    status,
    filters: Object.fromEntries(GATES.map((gate) => [gate, { passed: !failing.includes(gate) }])),
  }) as unknown as StockCandidate;

beforeEach(() => vi.resetAllMocks());

describe("PendingCandidates", () => {
  it("lists only stocks that are not on the watchlist, with the gates they fail", () => {
    render(
      <PendingCandidates
        candidates={[candidate("DIXON", "REJECTED", ["restrictions", "catalyst"]), candidate("SBIN", "FINAL_WATCHLIST")]}
        onAdd={vi.fn()}
      />,
    );
    const row = screen.getByRole("row", { name: /DIXON/ });
    expect(within(row).getByText("restrictions, catalyst")).toBeInTheDocument();
    expect(screen.queryByRole("row", { name: /SBIN/ })).not.toBeInTheDocument();
  });

  it("sends only what the user ticked: an unticked box vouches for nothing", async () => {
    const onAdd = vi.fn();
    const user = userEvent.setup();
    render(<PendingCandidates candidates={[candidate("DIXON", "REJECTED", ["restrictions"])]} onAdd={onAdd} />);

    await user.click(screen.getByRole("checkbox", { name: "DIXON is not circuit-prone" }));
    await user.click(screen.getByRole("button", { name: "Add DIXON to the watchlist" }));

    expect(onAdd).toHaveBeenCalledWith("DIXON", { circuitProne: false, freshNewsConfirmed: false });
  });

  it("renders nothing when every stock on the desk is on the watchlist", () => {
    const { container } = render(<PendingCandidates candidates={[candidate("SBIN", "FINAL_WATCHLIST")]} onAdd={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("SelectionLog", () => {
  it("shows the day's changes in plain words, newest first", async () => {
    vi.mocked(api.getDeskSelectionLog).mockResolvedValue({
      day: "2026-12-30",
      entries: [
        { at: "2026-12-30T10:05:00", symbol: "DIXON", was: null, now: "REJECTED" },
        { at: "2026-12-30T10:40:00", symbol: "DIXON", was: "REJECTED", now: "FINAL_WATCHLIST" },
      ],
    } as never);
    render(<SelectionLog changeKey="DIXON:REJECTED" />);

    const rows = await screen.findAllByRole("row");
    expect(rows[1]).toHaveTextContent("10:40DIXONRejected → Watchlist");
    expect(rows[2]).toHaveTextContent("10:05DIXONNot on desk → Rejected");
  });

  it("asks again when the desk changes", async () => {
    vi.mocked(api.getDeskSelectionLog).mockResolvedValue({ day: "2026-12-30", entries: [] } as never);
    const { rerender } = render(<SelectionLog changeKey="DIXON:REJECTED" />);
    expect(await screen.findByText("No changes yet today.")).toBeInTheDocument();
    rerender(<SelectionLog changeKey="DIXON:FINAL_WATCHLIST" />);
    expect(api.getDeskSelectionLog).toHaveBeenCalledTimes(2);
  });
});

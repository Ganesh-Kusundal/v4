import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ReviewPanel } from "../ReviewPanel";
import { CYCLES } from "./fixtures";

const panel = (cycle: (typeof CYCLES)[number], canAct = false, onTest = vi.fn(), onDiscard = vi.fn(), discarding = false) =>
  render(<ReviewPanel cycle={cycle} canAct={canAct} discarding={discarding} onTest={onTest} onDiscard={onDiscard} />);

it("proposal card shows diagnosis, hypothesis, diff, test result, status and reason", () => {
  panel(CYCLES[1]);

  const card = screen.getByRole("article", { name: /proposal p1/i });
  expect(within(card).getByText("Losses cluster in choppy trend buckets")).toBeInTheDocument();
  expect(within(card).getByText("Trading with VWAP avoids chop entries")).toBeInTheDocument();
  expect(within(card).getByText("vwap_side: with")).toBeInTheDocument();
  // Test result: the trial's own scorecard, its stressed twin and its Sharpe, as stored.
  expect(within(card).getByText("-₹1,500.00")).toBeInTheDocument();
  expect(within(card).getByText("-₹2,500.00")).toBeInTheDocument();
  expect(within(card).getByText("+0.40")).toBeInTheDocument();
  expect(within(card).getByText("rejected")).toBeInTheDocument();
  expect(within(card).getByText("net P&L not higher")).toBeInTheDocument();

  const invalid = screen.getByRole("article", { name: /proposal p2/i });
  expect(within(invalid).getByText("invalid")).toBeInTheDocument();
  expect(within(invalid).getByText("field not in menu")).toBeInTheDocument();
  expect(within(invalid).getByText(/not tested/i)).toBeInTheDocument();

  // The slice scorecard and the diagnostic table come from the cycle as stored.
  expect(screen.getByText("-3.21%")).toBeInTheDocument(); // the ledger's -3.2145678901234, two decimals
  expect(screen.getByText("620.12")).toBeInTheDocument(); // worst MAE, two decimals
  expect(screen.getByRole("table", { name: /diagnostics/i })).toBeInTheDocument();
  expect(screen.getByText(/vwap_side: 12/)).toBeInTheDocument();
});

it("a proposed proposal shows Test and Discard; a tested one shows none", () => {
  const onTest = vi.fn();
  const onDiscard = vi.fn();
  const tested = { ...CYCLES[1].proposals[0], proposal_id: "p4", status: "tested" };
  panel({ ...CYCLES[1], proposals: [...CYCLES[1].proposals, tested] }, true, onTest, onDiscard);

  const proposed = screen.getByRole("article", { name: /proposal p3/i });
  fireEvent.click(within(proposed).getByRole("button", { name: "Test" }));
  fireEvent.click(within(proposed).getByRole("button", { name: "Discard" }));
  expect(onTest).toHaveBeenCalledWith("p3");
  expect(onDiscard).toHaveBeenCalledWith("p3");

  for (const id of ["p1", "p2", "p4"]) {
    expect(within(screen.getByRole("article", { name: new RegExp(`proposal ${id}`, "i") })).queryAllByRole("button")).toHaveLength(0);
  }
});

it("Test waits for a run that accepts work; Discard writes no job and only waits for a discard in flight", () => {
  const { unmount } = panel(CYCLES[1], false);
  let proposed = screen.getByRole("article", { name: /proposal p3/i });
  expect(within(proposed).getByRole("button", { name: "Test" })).toBeDisabled();
  expect(within(proposed).getByRole("button", { name: "Discard" })).toBeEnabled();
  unmount();

  panel(CYCLES[1], true, vi.fn(), vi.fn(), true);
  proposed = screen.getByRole("article", { name: /proposal p3/i });
  expect(within(proposed).getByRole("button", { name: "Discard" })).toBeDisabled();
});

it("says so when the slice made no proposals", () => {
  panel(CYCLES[0]);
  expect(screen.getByText(/no proposals/i)).toBeInTheDocument();
});

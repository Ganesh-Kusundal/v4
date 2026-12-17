import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { ReviewPanel } from "../ReviewPanel";
import { CYCLES } from "./fixtures";

it("proposal card shows diagnosis, hypothesis, diff, test result, status and reason", () => {
  render(<ReviewPanel cycle={CYCLES[1]} />);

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

it("says so when the slice made no proposals", () => {
  render(<ReviewPanel cycle={CYCLES[0]} />);
  expect(screen.getByText(/no proposals/i)).toBeInTheDocument();
});

import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { DataPanel } from "../DataPanel";
import { RUN, TRIED } from "./fixtures";

it("tried ideas lists rejected proposals with reasons", () => {
  render(<DataPanel run={RUN} tried={TRIED.tried} />);

  const list = screen.getByRole("list", { name: /tried ideas/i });
  const items = within(list).getAllByRole("listitem");
  // The route returns the seed and every valid proposal; each shows its status, the rejected one is marked.
  expect(items).toHaveLength(3);
  expect(within(items[0]).getByText("seed")).toBeInTheDocument();
  expect(within(items[1]).getByText("side: long")).toBeInTheDocument();
  expect(within(items[1]).getByText("rejected")).toBeInTheDocument();
  expect(within(items[1]).getByText("net P&L not higher")).toBeInTheDocument();
  expect(items[1]).toHaveAttribute("data-rejected", "true");
  expect(within(items[2]).getByText("adopted")).toBeInTheDocument();
  expect(items[2]).toHaveAttribute("data-rejected", "false");

  expect(screen.getByText("RELIANCE, TCS")).toBeInTheDocument();
  expect(screen.getByText(RUN.survivorship_note)).toBeInTheDocument();
});

it("final report shows each criterion pass or fail and the verdict; without one it says validation has not run", () => {
  const { rerender } = render(<DataPanel run={RUN} tried={[]} />);
  expect(screen.getByText(/final validation has not run/i)).toBeInTheDocument();

  rerender(
    <DataPanel
      run={{
        ...RUN,
        final_report: {
          passed: false,
          criteria: [
            { name: "oos_sharpe", threshold: 1.0, value: -3.412345678, passed: false },
            { name: "oos_round_trips", threshold: 100, value: 141, passed: true },
          ],
        },
      }}
      tried={[]}
    />,
  );
  const table = screen.getByRole("table", { name: /final validation/i });
  const rows = within(table).getAllByRole("row");
  expect(within(rows[1]).getByText("oos_sharpe")).toBeInTheDocument();
  expect(within(rows[1]).getByText("fail")).toBeInTheDocument();
  expect(within(rows[1]).getByText("1.00")).toBeInTheDocument();
  expect(within(rows[1]).getByText("-3.41")).toBeInTheDocument();
  expect(within(rows[2]).getByText("pass")).toBeInTheDocument();
  // A count criterion is a whole number, not "100.00".
  expect(within(rows[2]).getByText("100")).toBeInTheDocument();
  expect(within(rows[2]).getByText("141")).toBeInTheDocument();
  expect(screen.getByText(/verdict: not passed/i)).toBeInTheDocument();
});

it("a run that stopped or failed says the final validation cannot run, not that it is pending", () => {
  for (const state of ["out", "failed"]) {
    const { unmount } = render(<DataPanel run={{ ...RUN, state }} tried={[]} />);
    expect(screen.getByText(/final validation cannot run/i)).toBeInTheDocument();
    expect(screen.queryByText(/has not run/i)).toBeNull();
    unmount();
  }
});

import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { DecisionGraph } from "../DecisionGraph";
import { CYCLES, V2 } from "./fixtures";

it("decision graph greys a context whose N is under 30 and never shows a model probability", () => {
  const { container } = render(<DecisionGraph ruleSet={V2} rows={CYCLES[1].rows} />);

  for (const column of ["Factors", "Context", "Regime", "Setup", "Action", "Execution"]) {
    expect(screen.getByRole("region", { name: column })).toBeInTheDocument();
  }
  // Each rule node shows the value that governs it.
  expect(within(screen.getByRole("region", { name: "Context" })).getByText("with")).toBeInTheDocument();

  const chop = screen.getByRole("group", { name: "trend: chop" });
  expect(chop).toHaveAttribute("data-low-sample", "true");
  expect(within(chop).getByText(/low sample/i)).toBeInTheDocument();
  // Measured counts, not estimates.
  expect(within(chop).getByText(/N 12/)).toBeInTheDocument();
  expect(within(chop).getByText(/3 won/)).toBeInTheDocument();

  const up = screen.getByRole("group", { name: "trend: up" });
  expect(up).toHaveAttribute("data-low-sample", "false");
  expect(within(up).queryByText(/low sample/i)).toBeNull();
  expect(within(up).getByText(/N 40/)).toBeInTheDocument();

  expect(container.textContent).not.toMatch(/probabilit|confidence|likelihood/i);
});

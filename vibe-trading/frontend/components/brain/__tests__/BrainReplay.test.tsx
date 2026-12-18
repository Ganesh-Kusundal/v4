import { render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { BrainReplay } from "../BrainReplay";
import { CYCLES, RUN } from "./fixtures";

const apiMock = vi.hoisted(() => ({ getChartHistory: vi.fn() }));
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});
vi.mock("@/components/backtest/ReplayPanel", () => ({ ReplayPanel: () => <div data-testid="replay" /> }));

it("clears a previous bars error when no slice is open", async () => {
  apiMock.getChartHistory.mockRejectedValue(new Error("lake offline"));
  const { rerender } = render(<BrainReplay run={RUN} cycle={CYCLES[1]} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("lake offline");
  rerender(<BrainReplay run={RUN} cycle={null} />);
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(screen.getByText(/no slices/i)).toBeInTheDocument();
});

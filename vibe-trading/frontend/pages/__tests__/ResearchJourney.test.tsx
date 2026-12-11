import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ResearchJourney } from "../ResearchJourney";

const apiMock = vi.hoisted(() => ({
  submitRun: vi.fn(),
  getRun: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

describe("ResearchJourney", () => {
  it("runs the screen stage and shows screened path + fill model from the server", async () => {
    apiMock.submitRun.mockResolvedValue({
      run_id: "screen-1", status: "running", mode: "screened", fill_model: "simulated", spec_hash: "h",
    });
    apiMock.getRun.mockResolvedValue({
      run_id: "screen-1", status: "completed", mode: "screened", fill_model: "simulated",
      result: { results: [{ symbol: "RELIANCE", score: 0.9, rank: 1 }] },
      metrics: undefined,
    });

    render(<ResearchJourney />);
    fireEvent.click(screen.getByRole("button", { name: /Run screen/ }));

    await waitFor(() => expect(apiMock.submitRun).toHaveBeenCalledTimes(1));
    expect((await screen.findAllByText(/screened/)).length).toBeGreaterThan(0);
    expect(screen.getByText(/RELIANCE/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Continue to backtest/ })).toBeInTheDocument();
  });
});

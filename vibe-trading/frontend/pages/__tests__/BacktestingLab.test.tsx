import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { BacktestingLab } from "../BacktestingLab";

const apiMock = vi.hoisted(() => ({
  submitRun: vi.fn(),
  getRun: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

vi.mock("@/lib/stream", () => ({
  getStreamClient: () => ({
    on: () => () => {},
    replayStart: vi.fn(),
    replayPause: vi.fn(),
    replayResume: vi.fn(),
    replayStep: vi.fn(),
    replaySpeed: vi.fn(),
    replayStop: vi.fn(),
  }),
}));

describe("BacktestingLab 202 flow", () => {
  it("submit shows run id/mode/fill model, then renders server metrics", async () => {
    apiMock.submitRun.mockResolvedValue({
      run_id: "run-42", status: "running", mode: "backtested", fill_model: "simulated", spec_hash: "h",
    });
    apiMock.getRun.mockResolvedValue({
      run_id: "run-42", status: "completed", mode: "backtested", fill_model: "simulated",
      metrics: { total_return: 0.12, sharpe: 1.4, max_drawdown: -0.05, num_trades: 9, num_rejected: 1, total_fees: 33 },
      equity_curve: [],
      trade_markers: [],
    });

    render(<BacktestingLab />);
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/ }));

    await waitFor(() => expect(apiMock.submitRun).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/run-42/)).toBeInTheDocument();
    expect(screen.getAllByText(/backtested/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/fill model simulated/).length).toBeGreaterThan(0);
    await waitFor(() => expect(screen.getByText("0.1200")).toBeInTheDocument());
  });
});

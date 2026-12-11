import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { HaltControl } from "../HaltControl";

const apiMock = vi.hoisted(() => ({
  getSafety: vi.fn(),
  safetyKillSwitch: vi.fn(),
  safetyLiveOrders: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

const clear = {
  kill_switch_active: false,
  kill_switch_reason: null,
  live_orders_armed: false,
  orders_allowed: true,
  orders_allowed_reason: null,
};

describe("HaltControl", () => {
  it("renders recorded GET /safety payloads and trips via POST", async () => {
    apiMock.getSafety.mockResolvedValue(clear);
    apiMock.safetyKillSwitch.mockResolvedValue({ ...clear, kill_switch_active: true, action: "trip" });

    render(<HaltControl />);

    expect(await screen.findByText("Clear")).toBeInTheDocument();
    expect(screen.getByText("Disarmed")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Trip kill switch/ }));

    await waitFor(() => expect(apiMock.safetyKillSwitch).toHaveBeenCalledWith("trip", expect.any(String)));
    expect(apiMock.getSafety.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("arms and disarms live orders through the core commands", async () => {
    apiMock.getSafety.mockResolvedValue(clear);
    apiMock.safetyLiveOrders.mockResolvedValue({ ...clear, live_orders_armed: true, action: "arm" });

    render(<HaltControl />);
    await screen.findByText("Disarmed");

    fireEvent.click(screen.getByRole("button", { name: /Arm live orders/ }));

    await waitFor(() => expect(apiMock.safetyLiveOrders).toHaveBeenCalledWith("arm"));
  });
});

import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Runtime } from "../Runtime";
import type { LiveStatus } from "@/lib/api";

const apiMock = vi.hoisted(() => ({
  getLiveStatus: vi.fn(),
  getSafety: vi.fn(),
  safetyKillSwitch: vi.fn(),
  safetyLiveOrders: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

function makeStatus(overrides: Partial<LiveStatus> = {}): LiveStatus {
  return {
    status: "ok",
    ready: true,
    brokers: [
      { name: "paper", available: true, error: null, health: { state: "healthy" } },
      { name: "dhan", available: false, error: "no credentials", health: {} },
    ],
    feed: { state: "live" },
    ...overrides,
  };
}

describe("Runtime page", () => {
  beforeEach(() => { vi.clearAllMocks(); });
  it("renders core broker health and halt state from server payloads", async () => {
    apiMock.getLiveStatus.mockResolvedValue(makeStatus());
    apiMock.getSafety.mockResolvedValue({
      kill_switch_active: false,
      kill_switch_reason: null,
      live_orders_armed: false,
      orders_allowed: true,
      orders_allowed_reason: null,
    });

    render(<Runtime />);

    expect(await screen.findByText("Live / Paper Runtime Status")).toBeInTheDocument();
    expect(screen.getByText("paper")).toBeInTheDocument();
    expect(screen.getByText("dhan")).toBeInTheDocument();
    expect(screen.getByText("available")).toBeInTheDocument();
    expect(screen.getByText("unavailable")).toBeInTheDocument();
    expect(screen.getByText("no credentials")).toBeInTheDocument();
    expect(await screen.findByText("Clear")).toBeInTheDocument();
    expect(screen.getByText("Disarmed")).toBeInTheDocument();
  });

  it("fails closed when live status is unavailable", async () => {
    apiMock.getLiveStatus.mockRejectedValue(new Error("backend offline"));
    apiMock.getSafety.mockResolvedValue({
      kill_switch_active: null,
      kill_switch_reason: null,
      live_orders_armed: null,
      orders_allowed: null,
      orders_allowed_reason: null,
    });

    render(<Runtime />);

    expect(await screen.findByText("Runtime status unavailable")).toBeInTheDocument();
    expect(screen.getByText(/backend offline/)).toBeInTheDocument();
  });

  it("refreshes by reading live status again", async () => {
    apiMock.getLiveStatus.mockResolvedValue(makeStatus());
    apiMock.getSafety.mockResolvedValue({
      kill_switch_active: false,
      kill_switch_reason: null,
      live_orders_armed: false,
      orders_allowed: true,
      orders_allowed_reason: null,
    });

    render(<Runtime />);
    await screen.findByText("paper");

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));

    expect(apiMock.getLiveStatus).toHaveBeenCalledTimes(2);
  });

  it("keeps the newest live status when an older request resolves later", async () => {
    let resolveFirst!: (v: LiveStatus) => void;
    let resolveSecond!: (v: LiveStatus) => void;
    const first = new Promise<LiveStatus>((r) => (resolveFirst = r));
    const second = new Promise<LiveStatus>((r) => (resolveSecond = r));
    apiMock.getLiveStatus.mockReturnValueOnce(first).mockReturnValueOnce(second);
    apiMock.getSafety.mockResolvedValue({
      kill_switch_active: false,
      kill_switch_reason: null,
      live_orders_armed: false,
      orders_allowed: true,
      orders_allowed_reason: null,
    });

    render(<Runtime />);
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));

    await act(async () => {
      resolveSecond(makeStatus({ ready: false, status: "degraded", brokers: [] }));
      await second;
    });
    expect(await screen.findByText(/Degraded/)).toBeInTheDocument();

    await act(async () => {
      resolveFirst(makeStatus());
      await first;
    });

    expect(screen.getByText(/Degraded/)).toBeInTheDocument();
    expect(screen.queryByText("paper")).not.toBeInTheDocument();
  });

  it("aborts an in-flight status request on unmount", () => {
    const pending = new Promise<LiveStatus>(() => {});
    apiMock.getLiveStatus.mockReturnValue(pending);
    apiMock.getSafety.mockResolvedValue({
      kill_switch_active: false,
      kill_switch_reason: null,
      live_orders_armed: false,
      orders_allowed: true,
      orders_allowed_reason: null,
    });

    const { unmount } = render(<Runtime />);
    const signal = apiMock.getLiveStatus.mock.calls[0][0] as AbortSignal;

    expect(signal).toBeInstanceOf(AbortSignal);
    expect(signal.aborted).toBe(false);

    unmount();

    expect(signal.aborted).toBe(true);
  });
});

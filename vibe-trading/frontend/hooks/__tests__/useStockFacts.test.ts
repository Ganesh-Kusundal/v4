import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useStockFacts } from "@/hooks/useStockFacts";
import { api } from "@/lib/api";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("useStockFacts", () => {
  it("reads again after a failed read even when the market is closed, and not after a good one", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-24T18:00:00+05:30") });
    const read = vi.spyOn(api, "getStockFacts").mockRejectedValueOnce(new Error("down")).mockResolvedValue([{ symbol: "TCS" }]);
    const { result } = renderHook(() => useStockFacts({ symbols: ["NSE:TCS"] }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(result.current.status).toBe("failed");
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(result.current.status).toBe("ready");
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(read).toHaveBeenCalledTimes(2);
  });
});

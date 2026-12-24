import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LiveQuote } from "@/hooks/useLiveQuotes";
import { api } from "@/lib/api";
import { useStockFacts } from "../useStockFacts";
import { useWorkspaceQuotes } from "../useWorkspaceQuotes";

const stream = vi.hoisted(() => ({ quotes: {} as Record<string, LiveQuote>, status: "live" }));
vi.mock("@/hooks/useLiveQuotes", () => ({ useLiveQuotes: () => ({ ...stream, lastTickAt: null }) }));

const IDS = ["NSE:RELIANCE"];
const at = (iso: string) => new Date(iso).getTime();

function batch(ts: number | null, ltp = 100) {
  return vi.spyOn(api, "getBatchQuotes").mockResolvedValue({
    quotes: { "NSE:RELIANCE": { instrument: "NSE:RELIANCE", ltp, change_pct: 1.5, ts } },
    errors: {},
    count: 1,
    ts: ts ?? 0,
  });
}

const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-24T11:00:00+05:30")); // a Thursday
  stream.quotes = {};
  stream.status = "live";
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("useWorkspaceQuotes", () => {
  it("polls every 5 s while the stream is down, says delayed, and stops when it is live again", async () => {
    stream.status = "reconnecting";
    const get = batch(at("2026-12-24T10:59:59+05:30"));
    const { result, rerender } = renderHook(() => useWorkspaceQuotes(IDS));
    await pass(0);
    expect(get).toHaveBeenCalledTimes(1);
    await pass(10_000);
    expect(get).toHaveBeenCalledTimes(3);
    expect(result.current.state).toBe("delayed");

    stream.status = "live";
    rerender();
    await pass(20_000);
    expect(get).toHaveBeenCalledTimes(3);
    expect(result.current.state).toBe("live");
    // Only the slow read of the change % goes on.
    await pass(10_000);
    expect(get).toHaveBeenCalledTimes(4);
  });

  it("keeps the change % from the batch quote when a stream price arrives", async () => {
    batch(at("2026-12-24T10:59:00+05:30"));
    const { result, rerender } = renderHook(() => useWorkspaceQuotes(IDS));
    await pass(0);
    stream.quotes = { "NSE:RELIANCE": { instrument: "NSE:RELIANCE", ltp: 101, changePct: undefined } };
    rerender();
    expect(result.current.quotes["NSE:RELIANCE"]).toMatchObject({ ltp: 101, changePct: 1.5 });
    expect(result.current.asOf).toBe(Date.now());
  });

  it("says closed outside market hours, and on a holiday when the newest price is from an earlier day", async () => {
    vi.setSystemTime(new Date("2026-12-24T18:00:00+05:30"));
    const close = at("2026-12-24T15:29:00+05:30");
    batch(close);
    stream.quotes = { "NSE:RELIANCE": { instrument: "NSE:RELIANCE", ltp: 100 } };
    const evening = renderHook(() => useWorkspaceQuotes(IDS));
    await pass(0);
    expect(evening.result.current).toMatchObject({ state: "closed", asOf: close });
    evening.unmount();

    vi.setSystemTime(new Date("2026-12-25T11:00:00+05:30")); // a Friday holiday
    const holiday = renderHook(() => useWorkspaceQuotes(IDS));
    await pass(0);
    expect(holiday.result.current).toMatchObject({ state: "closed", asOf: close });
  });

  it("tries again after a failed or partial read at 18:00, and stops once one succeeds", async () => {
    vi.setSystemTime(new Date("2026-12-24T18:00:00+05:30"));
    const close = at("2026-12-24T15:29:00+05:30");
    const get = batch(close);
    get.mockRejectedValueOnce(new Error("down"));
    get.mockResolvedValueOnce({ quotes: {}, errors: { "NSE:RELIANCE": { code: "timeout" } }, count: 0, ts: close });
    const { result } = renderHook(() => useWorkspaceQuotes(IDS));
    await pass(0);
    expect(result.current.state).toBe("none");
    await pass(70_000);
    expect(get).toHaveBeenCalledTimes(3);
    expect(result.current).toMatchObject({ state: "closed", asOf: close });
    await pass(120_000);
    expect(get).toHaveBeenCalledTimes(3);
  });

  it.each([
    ["during the session", "2026-12-24T14:30:00+05:30"],
    ["before the open", "2026-12-24T08:00:00+05:30"],
  ])("reads once more when a tab last read %s comes back after the close", async (_, left) => {
    vi.setSystemTime(new Date(left));
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const get = batch(at(left));
    const { result } = renderHook(() => useWorkspaceQuotes(IDS));
    await pass(0);

    visibility.mockReturnValue("hidden");
    vi.setSystemTime(new Date("2026-12-24T16:00:00+05:30"));
    const close = at("2026-12-24T15:29:00+05:30");
    const again = batch(close, 105); // a new spy: counts only the reads from here
    visibility.mockReturnValue("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(again).toHaveBeenCalledTimes(1);
    expect(result.current).toMatchObject({ state: "closed", asOf: close });
    expect(result.current.quotes["NSE:RELIANCE"].ltp).toBe(105);
    await pass(120_000);
    expect(again).toHaveBeenCalledTimes(1);
  });

  it("reads nothing when only the order of the list changes", async () => {
    const get = batch(at("2026-12-24T10:59:00+05:30"));
    const { rerender } = renderHook(({ ids }) => useWorkspaceQuotes(ids), {
      initialProps: { ids: ["NSE:RELIANCE", "NSE:TCS"] },
    });
    await pass(0);
    rerender({ ids: ["NSE:TCS", "NSE:RELIANCE"] });
    await pass(0);
    expect(get).toHaveBeenCalledTimes(1);
    rerender({ ids: ["NSE:TCS", "NSE:RELIANCE", "NSE:INFY"] });
    await pass(0);
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("after the close, takes a read with quotes and only unknown instruments as good", async () => {
    vi.setSystemTime(new Date("2026-12-24T18:00:00+05:30"));
    const close = at("2026-12-24T15:29:00+05:30");
    const quotes = { "NSE:RELIANCE": { instrument: "NSE:RELIANCE", ltp: 100, ts: close } };
    const get = batch(close);
    get.mockResolvedValueOnce({ quotes, errors: { "NSE:GONE": { code: "timeout" } }, count: 1, ts: close });
    get.mockResolvedValue({ quotes, errors: { "NSE:GONE": { code: "instrument_not_found" } }, count: 1, ts: close });
    renderHook(() => useWorkspaceQuotes(["NSE:RELIANCE", "NSE:GONE"]));
    await pass(200_000);
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("never shows the old price of a stock that was removed and added again", async () => {
    const time = at("2026-12-24T10:59:00+05:30");
    let answerLate: () => void = () => {};
    const get = batch(time);
    const { result, rerender } = renderHook(({ ids }) => useWorkspaceQuotes(ids), { initialProps: { ids: IDS } });
    await pass(0);
    expect(result.current.quotes["NSE:RELIANCE"].ltp).toBe(100);

    // One read is still on its way when the stock leaves the list.
    get.mockImplementationOnce(() => new Promise((resolve) => (answerLate = () =>
      resolve({ quotes: { "NSE:RELIANCE": { instrument: "NSE:RELIANCE", ltp: 100, ts: time } }, errors: {}, count: 1, ts: time }))));
    rerender({ ids: [...IDS, "NSE:INFY"] });
    get.mockRejectedValue(new Error("down"));
    rerender({ ids: ["NSE:TCS"] });
    await act(async () => answerLate());
    rerender({ ids: IDS });
    await pass(0);
    expect(result.current.quotes["NSE:RELIANCE"]).toBeUndefined();
  });

  describe("with quotes that have no time", () => {
    const send = (rerender: () => void, ltp: number) => {
      stream.quotes = { "NSE:RELIANCE": { instrument: "NSE:RELIANCE", ltp } };
      rerender();
    };

    it("does not say live for the snapshot sent on subscribe, but does for a real new price", async () => {
      batch(null);
      const { result, rerender } = renderHook(() => useWorkspaceQuotes(IDS));
      await pass(0);
      send(rerender, 100);
      send(rerender, 100); // the snapshot again, after a reconnect
      expect(result.current).toMatchObject({ state: "none", asOf: null });
      send(rerender, 100.5);
      expect(result.current).toMatchObject({ state: "live", asOf: Date.now() });
    });

    it("does not take the next day's snapshot for a new price", async () => {
      batch(null);
      const { result, rerender } = renderHook(() => useWorkspaceQuotes(IDS));
      await pass(0);
      send(rerender, 100);
      vi.setSystemTime(new Date("2026-12-25T11:00:00+05:30")); // a Friday holiday
      send(rerender, 101);
      expect(result.current).toMatchObject({ state: "none", asOf: null });
    });

    it("says closed after the close and delayed while the stream is down, with no time", async () => {
      stream.status = "reconnecting";
      batch(null);
      const { result } = renderHook(() => useWorkspaceQuotes(IDS));
      await pass(0);
      expect(result.current).toMatchObject({ state: "delayed", asOf: null });
      vi.setSystemTime(new Date("2026-12-24T18:00:00+05:30"));
      await pass(60_000);
      expect(result.current).toMatchObject({ state: "closed", asOf: null });
    });
  });
});

describe("useStockFacts", () => {
  it("asks for bare symbols, keeps rows on a failed refresh and never shows another stock's rows", async () => {
    const get = vi.spyOn(api, "getStockFacts").mockResolvedValue([{ symbol: "TCS" }]);
    const { result, rerender } = renderHook(({ id }) => useStockFacts({ symbols: [id] }), {
      initialProps: { id: "NSE:TCS" },
    });
    await pass(0);
    expect(get).toHaveBeenCalledWith({ symbols: ["TCS"] });
    get.mockRejectedValue(new Error("down"));
    await pass(60_000);
    expect(result.current).toMatchObject({ status: "ready", rows: [{ symbol: "TCS" }] });
    rerender({ id: "NSE:INFY" });
    expect(result.current).toMatchObject({ status: "loading", rows: [] });
    await pass(0);
    expect(result.current.status).toBe("failed");
  });
});

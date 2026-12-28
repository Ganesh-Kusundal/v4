import { describe, expect, it } from "vitest";
import {
  dashboardOverviewPollMs,
  gatewayLiveIndexId,
  overlayBenchmark,
  overlayLiveIndex,
} from "../liveIndices";

describe("gatewayLiveIndexId", () => {
  it("maps headline Yahoo symbols to gateway IDX ids", () => {
    expect(gatewayLiveIndexId("^NSEI")).toBe("IDX:NIFTY");
    expect(gatewayLiveIndexId("^NSEBANK")).toBe("IDX:BANKNIFTY");
    expect(gatewayLiveIndexId("^BSESN")).toBe("IDX:SENSEX");
    expect(gatewayLiveIndexId("^INDIAVIX")).toBe("IDX:INDIA VIX");
    expect(gatewayLiveIndexId("^CNXIT")).toBe("IDX:NIFTY IT");
  });

  it("returns null for symbols with no gateway live id", () => {
    expect(gatewayLiveIndexId("^GSPC")).toBeNull();
    expect(gatewayLiveIndexId("GOLDBEES.NS")).toBeNull();
    expect(gatewayLiveIndexId("USDINR=X")).toBeNull();
  });
});

describe("overlayLiveIndex", () => {
  const item = { symbol: "^NSEI", last: 100, prev_close: 100, change_1d_pct: 0 };

  it("prefers the quote changePct when present", () => {
    const out = overlayLiveIndex(item, { ltp: 103, changePct: 2.5 });
    expect(out.last).toBe(103);
    expect(out.change_1d_pct).toBe(2.5);
  });

  it("drops the REST change when the quote lacks changePct: it belongs to an older price", () => {
    const out = overlayLiveIndex(item, { ltp: 102 });
    expect(out.change_1d_pct).toBeNull();
    expect(out.last).toBe(102);
  });

  it("passes the item through untouched without a quote", () => {
    expect(overlayLiveIndex(item, undefined)).toBe(item);
  });
});

describe("overlayBenchmark", () => {
  const base = { symbol: "NIFTY", last: 100, changePct: 0.1 };

  it("shows the live price with its own change, or with none", () => {
    expect(overlayBenchmark(base, { ltp: 99, changePct: -0.9 })).toEqual({ symbol: "NIFTY", last: 99, changePct: -0.9 });
    expect(overlayBenchmark(base, { ltp: 99 })).toEqual({ symbol: "NIFTY", last: 99, changePct: null });
  });

  it("keeps the server pair without a live quote", () => {
    expect(overlayBenchmark(base, undefined)).toBe(base);
  });
});

describe("dashboardOverviewPollMs", () => {
  it("polls only while the socket is not live", () => {
    expect(dashboardOverviewPollMs("live")).toBeNull();
    expect(dashboardOverviewPollMs("connecting")).toBe(30000);
    expect(dashboardOverviewPollMs("reconnecting")).toBe(30000);
    expect(dashboardOverviewPollMs("idle")).toBe(30000);
  });
});

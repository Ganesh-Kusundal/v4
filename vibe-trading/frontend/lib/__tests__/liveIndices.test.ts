import { describe, expect, it } from "vitest";
import {
  dashboardOverviewPollMs,
  gatewayLiveIndexId,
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

  it("keeps the REST change when the quote lacks changePct (never derived)", () => {
    const out = overlayLiveIndex(item, { ltp: 102 });
    expect(out.change_1d_pct).toBe(0);
    expect(out.last).toBe(102);
  });

  it("passes the item through untouched without a quote", () => {
    expect(overlayLiveIndex(item, undefined)).toBe(item);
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

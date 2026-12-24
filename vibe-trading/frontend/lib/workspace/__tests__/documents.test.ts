import { describe, expect, it } from "vitest";
import { drawingsId, parseLayout, parseWatchlist } from "../documents";

describe("parseWatchlist", () => {
  it("keeps at most 50 stocks, without repeats, and rejects a watchlist that is not a list of strings", () => {
    const many = Array.from({ length: 60 }, (_, i) => `NSE:S${i}`);
    expect(parseWatchlist({ v: 1, symbols: ["NSE:S0", ...many] })).toEqual({ v: 1, symbols: many.slice(0, 50) });
    for (const bad of [null, "NSE:S0", {}, { v: 2, symbols: [] }, { v: 1, symbols: "NSE:S0" }, { v: 1, symbols: [1] }]) {
      expect(parseWatchlist(bad)).toBeNull();
    }
  });
});

describe("parseLayout", () => {
  const layout = {
    v: 1,
    symbol: "NSE:M&M",
    interval: "5m",
    listWidth: 240,
    widget: { version: 1 },
    shownAgainst: { symbol: "NSE:M&M", interval: "5m", lastTime: 1700000000 },
  };

  it("reads a saved layout, with or without chart state, and rejects anything else", () => {
    expect(parseLayout(layout)).toEqual(layout);
    const bare = { ...layout, widget: null, shownAgainst: null };
    expect(parseLayout(bare)).toEqual(bare);
    const bad = [
      { v: 2 },
      { symbol: "BSE:INFY" },
      { symbol: 1 },
      { interval: "2m" },
      { listWidth: "240" },
      { widget: "x" },
      { widget: undefined },
      { shownAgainst: { symbol: "NSE:M&M", interval: "5m" } },
    ];
    for (const change of bad) expect(parseLayout({ ...layout, ...change })).toBeNull();
    expect(parseLayout(null)).toBeNull();
  });

  it("names a stock's drawings document", () => {
    expect(drawingsId("NSE:M%26M")).toBe("workspace:drawings:NSE:M%26M");
  });
});

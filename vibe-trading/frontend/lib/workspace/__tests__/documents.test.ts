import { describe, expect, it } from "vitest";
import { parseWatchlist } from "../documents";

describe("parseWatchlist", () => {
  it("keeps at most 50 stocks, without repeats, and rejects a watchlist that is not a list of strings", () => {
    const many = Array.from({ length: 60 }, (_, i) => `NSE:S${i}`);
    expect(parseWatchlist({ v: 1, symbols: ["NSE:S0", ...many] })).toEqual({ v: 1, symbols: many.slice(0, 50) });
    for (const bad of [null, "NSE:S0", {}, { v: 2, symbols: [] }, { v: 1, symbols: "NSE:S0" }, { v: 1, symbols: [1] }]) {
      expect(parseWatchlist(bad)).toBeNull();
    }
  });
});

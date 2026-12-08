import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { GATEWAY_INDEX_IDS, resetGatewayCache } from "../services/gateway.ts";
import { getIndianSectorHeatmap, resetMarketDataCache } from "../services/marketData.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

// Ten bars, closes 1000..1009, stamped at IST session midnight: the last session
// is 2026-11-11 and the one before it closes at 1008.
/** Start of an IST session as the epoch ms a broker would stamp its daily candle with. */
function sessionStart(day: string): number {
  const [y, m, d] = day.split("-").map(Number);
  return Date.UTC(y, m - 1, d) - 5.5 * 3600 * 1000;
}

const DAY_MS = 86_400_000;

type StubOptions = {
  /** Session day of the newest bar; the ten bars count back from it. */
  lastBarDay?: string;
  /** Session day the quote is stamped in. */
  quoteDay?: string;
  /** Drop `ohlc` from the quote, so no session-open fallback exists. */
  noOpen?: boolean;
  /** Instrument ids whose quote has no LTP. */
  unpriced?: string[];
  ltp?: number;
  open?: number;
};

function barsPayload(instrument: string, lastBarDay = "2026-11-11") {
  const end = sessionStart(lastBarDay);
  return {
    instrument,
    timeframe: "1d",
    source: "gateway",
    broker: "upstox",
    bars: Array.from({ length: 10 }, (_, i) => ({
      t: end - (9 - i) * DAY_MS,
      o: 999 + i,
      h: 1011 + i,
      l: 995 + i,
      c: 1000 + i,
      v: 100_000,
    })),
    coverage: { from: "x", to: "y", requested: 10, returned: 10, complete: true },
  };
}

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

/**
 * Index quotes come back the way the gateway sends them: `prev_close: null`, so
 * the day change has to be taken from the previous daily bar. `unpriced` names ids
 * whose quote has no LTP, to prove the series still carries the tile.
 */
function stubQuotes(opts: StubOptions = {}) {
  const unpriced = opts.unpriced ?? [];
  const lastBarDay = opts.lastBarDay ?? "2026-11-11";
  const quoteTs = sessionStart(opts.quoteDay ?? lastBarDay);
  resetGatewayCache();
  resetMarketDataCache();
  process.env.GATEWAY_URL = "http://gw.test";
  const calls = { quotes: [] as string[], histories: [] as string[], direct: 0 };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("gw.test/v1/quote/")) {
      const id = decodeURIComponent(u.split("?")[0].split("/v1/quote/")[1] ?? "");
      calls.quotes.push(id);
      if (unpriced.includes(id)) {
        return jsonRes({
          instrument: id,
          ltp: null,
          bid: null,
          ask: null,
          volume: null,
          oi: null,
          prev_close: null,
          ohlc: null,
          ts: null,
          broker: "upstox",
        });
      }
      const ltpVal = opts.ltp ?? 1015;
      const openVal = opts.open ?? 1006;
      return jsonRes({
        instrument: id,
        ltp: ltpVal,
        bid: ltpVal - 1,
        ask: ltpVal + 1,
        volume: null,
        oi: null,
        prev_close: null,
        ohlc: opts.noOpen ? null : { open: openVal, high: Math.max(ltpVal, openVal), low: Math.min(ltpVal, openVal), close: ltpVal },
        ts: quoteTs,
        broker: "upstox",
      });
    }
    if (u.includes("gw.test/v1/history/")) {
      const id = decodeURIComponent(u.split("?")[0].split("/v1/history/")[1] ?? "");
      calls.histories.push(id);
      return jsonRes(barsPayload(id, lastBarDay));
    }
    if (u.includes("gw.test")) return jsonRes({ error: { code: "capability_not_supported", message: "off" } }, 501);
    calls.direct += 1;
    return jsonRes({ error: { code: "no_direct_feed", message: "u" } }, 599);
  }) as typeof fetch;
  return calls;
}

test("the heatmap prices every tile from a gateway index quote", async () => {
  const calls = stubQuotes();
  const got = await getIndianSectorHeatmap();

  // The eight sector indices plus the two benchmarks, each under its IDX: id.
  const wanted = ["^NSEI", "^BSESN", "^NSEBANK", "^CNXIT", "^CNXPHARMA", "^CNXAUTO", "^CNXFMCG", "^CNXMETAL", "^CNXENERGY", "^CNXREALTY"].map(
    (s) => GATEWAY_INDEX_IDS[s],
  );
  assert.deepEqual([...new Set(calls.quotes)].sort(), [...wanted].sort(), calls.quotes.join(","));
  assert.ok(calls.quotes.every((id) => id.startsWith("IDX:")), "no broker leg for an index");
  assert.equal(calls.direct, 0);

  assert.equal(got.market, "IN");
  assert.equal(got.currency, "INR");
  assert.equal(got.benchmarks.nifty50.last, 1015);
  assert.equal(got.benchmarks.nifty50.source, "gateway");
  // prev_close is null on an index quote, so the previous daily bar (1008) prices
  // the move: (1015 - 1008) / 1008.
  assert.equal(got.benchmarks.nifty50.changePct, 0.69);
  assert.equal(got.benchmarks.sensex.last, 1015);

  assert.equal(got.sectors.length, 8);
  for (const sector of got.sectors) {
    assert.equal(GATEWAY_INDEX_IDS[sector.indexSymbol]?.startsWith("IDX:"), true, sector.sector);
    assert.equal(sector.indexLevel, 1015);
    assert.equal(sector.changePct, 0.69);
    assert.equal(sector.source, "gateway");
    assert.equal(sector.currency, "INR");
  }
  const banking = got.sectors.find((s) => s.sector === "Banking");
  assert.equal(banking?.indexSymbol, "^NSEBANK");
  // (1015 - bars[len-6]=1004) / 1004 — the 5-day window still comes from history.
  assert.equal(banking?.change5dPct, 1.1);
  assert.equal(banking?.status, "Strong");
});

test("a tile whose quote has no price keeps the series level", async () => {
  const calls = stubQuotes({ unpriced: ["IDX:NIFTY METAL"] });
  const got = await getIndianSectorHeatmap();
  const metals = got.sectors.find((s) => s.sector === "Metals");
  assert.equal(metals?.indexLevel, 1009, "the newest bar stands in for a missing LTP");
  assert.equal(metals?.changePct, 0.1); // (1009 - 1008) / 1008
  assert.equal(metals?.source, "gateway");
  assert.ok(calls.quotes.includes("IDX:NIFTY METAL"));
  assert.equal(calls.direct, 0);
});

test("the day change is one session when history ends a session before the quote", async () => {
  // The quote is stamped in the 2026-11-12 session while the newest daily bar is
  // the 2026-11-11 close (1009). Reading the series positionally would take
  // bars[len-2] = 1008 and show a two-session move as "today's".
  stubQuotes({ quoteDay: "2026-11-12" });
  const got = await getIndianSectorHeatmap();

  assert.equal(got.as_of, "2026-11-12", "as_of is the session the live quote belongs to");
  // (1015 - 1009) / 1009 — the close of the session before the priced one.
  assert.equal(got.benchmarks.nifty50.changePct, 0.59);
  const banking = got.sectors.find((s) => s.sector === "Banking");
  assert.equal(banking?.changePct, 0.59);
  assert.equal(banking?.status, "Mixed", "0.59% is under the Strong threshold");
  // Five sessions back from 2026-11-12 is the 2026-11-07 close (1005).
  assert.equal(banking?.change5dPct, 1);
});

test("a tile with no session-correct baseline reports null, not a flat 0%", async () => {
  // The quote is stamped 2026-11-02, the first bar day of the series, and the
  // quote carries neither prev_close nor an open, so nothing honest exists to
  // measure the move against. The stamp day wins (a bar exists on it, AC-1)
  // and the change reports null — unknown, never a fabricated flat zero.
  stubQuotes({ quoteDay: "2026-11-02", noOpen: true });
  const got = await getIndianSectorHeatmap();

  assert.equal(got.as_of, "2026-11-02");
  assert.equal(got.benchmarks.nifty50.changePct, null);
  const banking = got.sectors.find((s) => s.sector === "Banking");
  assert.equal(banking?.changePct, null);
  assert.equal(banking?.change5dPct, null);
  assert.equal(banking?.status, "Mixed");
  assert.equal(banking?.indexLevel, 1015, "the level is still the live quote");
});

test("a weekend REST quote repeating Friday close snaps as_of back to Friday instead of reporting 0.00%", async () => {
  // History ends Friday 2026-12-04 with close 1009 (Thursday 2026-12-03 closed at 1008).
  // Upstox REST quotes on Sunday 2026-12-06 carry Sunday ts, prev_close: null, and Friday's closing LTP=1009.
  stubQuotes({
    lastBarDay: "2026-12-04",
    quoteDay: "2026-12-06",
    ltp: 1009,
    open: 999 + 9,
  });
  const got = await getIndianSectorHeatmap();

  assert.equal(got.as_of, "2026-12-04", "weekend quote must snap session date back to last market session");
  // (1009 - 1008) / 1008 = +0.10%, NOT 0.00%
  assert.equal(got.benchmarks.nifty50.changePct, 0.1);
  const banking = got.sectors.find((s) => s.sector === "Banking");
  assert.equal(banking?.changePct, 0.1);
});

test("spec 0006 AC-1: a Sunday stamp with a fresh tick still reports the Friday session", async () => {
  // The quote stamp day (Sunday 2026-12-06) has no bar, so it can never move the
  // session day (spec 0006 AC-1 / flow F14) even when ltp differs from Friday's
  // close. The Friday move is priced against Thursday's close; never Sunday 0%.
  stubQuotes({
    lastBarDay: "2026-12-04",
    quoteDay: "2026-12-06",
    ltp: 1010,
    open: 1008,
  });
  const got = await getIndianSectorHeatmap();

  assert.equal(got.as_of, "2026-12-04");
  // (1010 - 1008) / 1008
  assert.equal(got.benchmarks.nifty50.changePct, 0.2);
  const banking = got.sectors.find((s) => s.sector === "Banking");
  assert.equal(banking?.changePct, 0.2);
});

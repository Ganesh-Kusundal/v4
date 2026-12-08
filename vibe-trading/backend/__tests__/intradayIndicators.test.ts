import assert from "node:assert/strict";
import { test } from "node:test";

import type { IntradayBar } from "../services/marketData.ts";
import {
  openingRange,
  olsBeta,
  sessionVwap,
  volumePace,
  wilderAtr,
} from "../services/intradayIndicators.ts";

function bar(
  time: string,
  o: number,
  h: number,
  l: number,
  c: number,
  v: number,
): IntradayBar {
  return { time, open: o, high: h, low: l, close: c, volume: v };
}

// 15m fixture, 2026-12-04: typical prices are 100, 110, 106.666667.
const FIXTURE: IntradayBar[] = [
  bar("2026-12-04T09:15:00", 100, 110, 90, 100, 1000),
  bar("2026-12-04T09:30:00", 100, 120, 95, 115, 2000),
  bar("2026-12-04T09:45:00", 115, 115, 100, 105, 1000),
];

test("sessionVwap matches the hand-checked typical-price accumulation", () => {
  // cumTP*V: 100*1000=100000 -> 100; +110*2000=320000/3000 -> 106.6667;
  // +106.666667*1000 -> 426666.667/4000 -> 106.6667.
  assert.deepEqual(sessionVwap(FIXTURE), [100, 106.6667, 106.6667]);
});

test("sessionVwap resets at the IST day boundary and is null on zero volume", () => {
  const twoDays = [
    ...FIXTURE,
    bar("2026-12-07T09:15:00", 200, 210, 190, 200, 0),
    bar("2026-12-07T09:30:00", 200, 220, 195, 215, 500),
  ];
  const got = sessionVwap(twoDays);
  assert.equal(got[3], null, "zero cumulative volume in the new session is null, never 0");
  assert.equal(got[4], 210, "new session accumulates from its own first bar");
  assert.deepEqual(sessionVwap([]), []);
  assert.deepEqual(
    sessionVwap([bar("2026-12-04T09:15:00", 1, 1, 1, 1, 0)]),
    [null],
  );
});

test("openingRange 15m needs the 09:15 bar; a late first bar is incomplete", () => {
  assert.deepEqual(openingRange(FIXTURE, "15m"), { high: 110, low: 90, complete: true });
  const late = FIXTURE.slice(1);
  const got = openingRange(late, "15m");
  assert.equal(got.complete, false, "first bar at 09:30 must flag incomplete, never shift silently");
  assert.equal(got.high, null);
  assert.equal(got.low, null);
});

test("openingRange 5m needs 09:15, 09:20 and 09:25 bars", () => {
  const bars5m = [
    bar("2026-12-04T09:15:00", 100, 105, 98, 102, 500),
    bar("2026-12-04T09:20:00", 102, 108, 100, 106, 600),
    bar("2026-12-04T09:25:00", 106, 107, 101, 103, 400),
    bar("2026-12-04T09:30:00", 103, 120, 102, 118, 900),
  ];
  assert.deepEqual(openingRange(bars5m, "5m"), { high: 108, low: 98, complete: true });
  const missingMiddle = [bars5m[0], bars5m[2], bars5m[3]];
  assert.equal(openingRange(missingMiddle, "5m").complete, false);
});

test("wilderAtr seeds with the SMA of the first period TRs, then Wilder-recurs", () => {
  // 20 bars with true ranges 1..20: close flat at 100, high = 100 + TR/2,
  // low = 100 - TR/2 (TR[0] is high-low by definition).
  const bars: IntradayBar[] = Array.from({ length: 20 }, (_, i) => {
    const tr = i + 1;
    return bar(
      `2026-12-04T09:${String(15 + i * 5).padStart(2, "0")}:00`,
      100,
      100 + tr / 2,
      100 - tr / 2,
      100,
      100,
    );
  });
  // Seed at bar 14: mean(1..14) = 7.5. Then iterate TRs 15..20.
  let expected = 7.5;
  for (let tr = 15; tr <= 20; tr++) expected = (expected * 13 + tr) / 14;
  const got = wilderAtr(bars, 14);
  assert.ok(got !== null);
  assert.ok(Math.abs(got - expected) < 1e-9, `${got} vs ${expected}`);
  assert.equal(wilderAtr(bars.slice(0, 13), 14), null, "fewer than period bars is null");
});

test("volumePace same-minutes method compares against prior sessions' same window", () => {
  const prior: IntradayBar[] = [
    bar("2026-12-03T09:15:00", 1, 1, 1, 1, 1000),
    bar("2026-12-03T09:30:00", 1, 1, 1, 1, 1000),
    bar("2026-12-03T10:00:00", 1, 1, 1, 1, 9000), // at the window end: excluded
  ];
  const got = volumePace({
    todayBars: FIXTURE,
    priorSessions: [prior],
    avgDailyVolume: 100_000,
    nowMinutesIST: 600, // 10:00 IST -> 45 elapsed minutes
  });
  assert.equal(got.method, "same-minutes");
  assert.equal(got.elapsedMinutes, 45);
  // Today traded 4000 in the window; prior same-window traded 2000.
  assert.equal(got.ratio, 2);
});

test("volumePace falls back to elapsed fraction of avg daily volume", () => {
  const got = volumePace({
    todayBars: FIXTURE,
    priorSessions: [],
    avgDailyVolume: 150_000,
    nowMinutesIST: 600,
  });
  assert.equal(got.method, "elapsed-fraction");
  // Expected = 150000 * 45/375 = 18000; today 4000 -> 0.2222.
  assert.ok(got.ratio !== null && Math.abs(got.ratio - 4000 / 18000) < 1e-9);
  const zero = volumePace({
    todayBars: FIXTURE,
    priorSessions: [],
    avgDailyVolume: 0,
    nowMinutesIST: 600,
  });
  assert.equal(zero.ratio, null, "zero expected volume is unknown, never 0 or Infinity");
});

test("olsBeta recovers an exact 2x slope and is null on degenerate input", () => {
  // Bench returns alternate +5%/-2% (variance > 0); stock returns are exactly
  // twice the bench returns each period, so the OLS slope is exactly 2.
  // (Constant +5% bench returns would have zero variance and beta undefined.)
  const stock = [100];
  const bench = [100];
  for (let i = 0; i < 40; i++) {
    const benchReturn = i % 2 === 0 ? 0.05 : -0.02;
    bench.push(bench[bench.length - 1] * (1 + benchReturn));
    stock.push(stock[stock.length - 1] * (1 + 2 * benchReturn));
  }
  const got = olsBeta(stock, bench);
  assert.ok(got.beta !== null && Math.abs(got.beta - 2) < 1e-9, JSON.stringify(got));
  assert.equal(got.sessions, 40);
  assert.equal(olsBeta([100, 101], [100, 101]).beta, null, "too few pairs is unknown");
  assert.equal(
    olsBeta(Array(40).fill(100), Array(40).fill(100)).beta,
    null,
    "constant benchmark has zero variance",
  );
});

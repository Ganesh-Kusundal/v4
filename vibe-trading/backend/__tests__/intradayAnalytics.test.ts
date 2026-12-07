import assert from "node:assert/strict";
import { test } from "node:test";
import {
  calculateNseIntradayCharges,
  computeOlsBeta,
  computeSessionVwapAndOrb,
  roundToTick,
  wilderAtr,
} from "../services/intradayAnalytics.ts";
import type { GatewayBar } from "../services/gateway.ts";

function istBarMs(dateIso: string, hh: number, mm: number): number {
  const [y, m, d] = dateIso.split("-").map(Number);
  return Date.UTC(y, m - 1, d, hh, mm) - 5.5 * 3_600_000;
}

test("computeSessionVwapAndOrb filters NSE hours, computes VWAP/ORB/15m-ATR & volume breakout", () => {
  const bars: GatewayBar[] = [];
  // Previous session bars (2026-12-03) to warm up 15m ATR(14)
  for (let i = 0; i < 36; i++) {
    const mins = 9 * 60 + 15 + i * 5;
    bars.push({
      t: istBarMs("2026-12-03", Math.floor(mins / 60), mins % 60),
      o: 100 + i * 0.1,
      h: 101 + i * 0.1,
      l: 99.5 + i * 0.1,
      c: 100.5 + i * 0.1,
      v: 10_000,
    });
  }

  // Target session bars (2026-12-04):
  // Out-of-session pre-market bar (should be excluded from VWAP & ORB)
  bars.push({ t: istBarMs("2026-12-04", 9, 5), o: 80, h: 80, l: 80, c: 80, v: 999_999 });

  // First 6 regular 5m bars (09:15..09:40 -> 30m ORB; first 3 -> 15m ORB): range 100..104
  for (let i = 0; i < 6; i++) {
    const mins = 9 * 60 + 15 + i * 5;
    bars.push({
      t: istBarMs("2026-12-04", Math.floor(mins / 60), mins % 60),
      o: 101,
      h: i < 3 ? 102 : 104,
      l: i < 3 ? 100 : 99.5,
      c: 101.5,
      v: 10_000,
    });
  }

  // Breakout bars with 2.5x volume above 15m ORB high (102) & 30m ORB high (104)
  for (let i = 6; i < 12; i++) {
    const mins = 9 * 60 + 15 + i * 5;
    bars.push({
      t: istBarMs("2026-12-04", Math.floor(mins / 60), mins % 60),
      o: 103,
      h: 108,
      l: 102.5,
      c: 107.5,
      v: i === 11 ? 30_000 : 20_000,
    });
  }

  // Post-close bar (should be excluded)
  bars.push({ t: istBarMs("2026-12-04", 15, 35), o: 200, h: 200, l: 200, c: 200, v: 999_999 });

  const got = computeSessionVwapAndOrb(bars, { orbMinutes: 15, livePrice: 107.5 });
  assert.ok(got);
  assert.equal(got.sessionDate, "2026-12-04");
  assert.equal(got.barCount5m, 12);
  assert.equal(got.orb15High, 102);
  assert.equal(got.orb15Low, 100);
  assert.equal(got.orb30High, 104);
  assert.equal(got.orb30Low, 99.5);
  assert.equal(got.orbDirection, "BULLISH");
  assert.equal(got.orbBreakoutWithVolume, true);
  assert.ok(got.breakoutVolumeMultiple >= 1.2);
  assert.ok(got.vwap > 101 && got.vwap < 107.5);
  assert.equal(got.vwapStatus, "Above VWAP (Support Holding)");
  assert.ok(got.vwapUpper1 >= got.vwap);
  assert.ok(got.vwapLower1 <= got.vwap);
  assert.ok(got.atr15m > 0);
  assert.ok(got.atr15mPct > 0);
});

test("computeOlsBeta recovers exact return slope vs Nifty and rejects short samples", () => {
  const bench = Array.from({ length: 30 }, (_, i) => ({
    time: `2026-11-${String(i + 1).padStart(2, "0")}`,
    close: 20_000 * Math.pow(1 + (i % 2 === 0 ? 0.01 : -0.005), i),
  }));
  // Reconstruct stock with exactly 2x daily return vs benchmark
  const stock = [{ time: bench[0].time, close: 1000 }];
  for (let i = 1; i < bench.length; i++) {
    const rm = (bench[i].close - bench[i - 1].close) / bench[i - 1].close;
    stock.push({ time: bench[i].time, close: stock[i - 1].close * (1 + 2.0 * rm) });
  }
  const beta = computeOlsBeta(stock, bench);
  assert.equal(beta, 2.0);
  assert.equal(computeOlsBeta(stock.slice(0, 10), bench), null);
});

test("calculateNseIntradayCharges matches NSE MIS & CNC fee model and roundToTick", () => {
  const mis = calculateNseIntradayCharges(100, 1000, 1010, "MIS");
  // Buy = 1,00,000 -> brok capped 20; Sell = 1,01,000 -> brok capped 20 => brok 40
  assert.equal(mis.brokerage, 40);
  // Sell STT 0.025% of 101,000 = 25.25
  assert.equal(mis.stt, 25.25);
  assert.ok(mis.totalCharges > 70 && mis.totalCharges < 95);
  assert.ok(mis.breakevenMovePct > 0.07 && mis.breakevenMovePct < 0.1);

  const cnc = calculateNseIntradayCharges(100, 1000, 1010, "CNC");
  // CNC STT 0.1% on both legs = 201.00
  assert.equal(cnc.stt, 201);
  assert.ok(cnc.totalCharges > mis.totalCharges);

  assert.equal(roundToTick(2546.03, 0.05), 2546.05);
  assert.equal(roundToTick(2546.02, 0.05), 2546);
});

test("wilderAtr matches Python Wilder recurrence on a true-range ramp", () => {
  // TR[i] = i+1 for i=0..19 (first TR is high-low; closes constant at 100).
  const bars = Array.from({ length: 20 }, (_, i) => {
    const half = (i + 1) / 2;
    return { high: 100 + half, low: 100 - half, close: 100 };
  });
  const got = wilderAtr(bars, 14);
  assert.ok(got !== null);
  // Seed avg(1..14)=7.5 at index 13, then (prev*13+TR)/14 through TR=20.
  assert.ok(Math.abs(got - 11.1668) < 0.001, `expected ~11.1668, got ${got}`);
  // The plain mean of the last 14 true ranges would be 13.5; Wilder differs.
  assert.ok(Math.abs(got - 13.5) > 1);
});

test("wilderAtr returns null before one full period of bars", () => {
  const bars = Array.from({ length: 13 }, (_, i) => {
    const half = (i + 1) / 2;
    return { high: 100 + half, low: 100 - half, close: 100 };
  });
  assert.equal(wilderAtr(bars, 14), null);
});

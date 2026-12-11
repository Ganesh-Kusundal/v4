// W0 T3 (single-process refactor): capture current TS outputs over a fixed
// input table into tests/golden/fixtures/ts_parity/*.json. Running this test
// (re)writes the fixtures; the values are today's behavior, recorded as the
// parity oracle for the later Python ports — not endorsed as correct.
//
// Per corrections C11/R9, sizing/gates/fees fixtures are NOT captured here:
// they move to the end of wave 1 (INT, after W1C). This file captures only
// indicators (sessionVwap, wilderAtr, olsBeta) and options (bsmPriceAndGreeks).

import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { test } from "node:test";

import {
  olsBeta,
  sessionVwap,
  wilderAtr,
} from "../services/intradayIndicators.ts";
import { bsmPriceAndGreeks } from "../services/optionsMath.ts";
import type { IntradayBar } from "../services/marketData.ts";

const OUT_DIR = new URL("../../../tests/golden/fixtures/ts_parity/", import.meta.url);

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

const VWAP_BARS: IntradayBar[] = [
  bar("2026-12-04T09:15:00", 100, 110, 90, 100, 1000),
  bar("2026-12-04T09:30:00", 100, 120, 95, 115, 2000),
  bar("2026-12-04T09:45:00", 115, 115, 100, 105, 1000),
  bar("2026-12-07T09:15:00", 200, 210, 190, 200, 0),
  bar("2026-12-07T09:30:00", 200, 220, 195, 215, 500),
];

// 20 bars, close rising 100..119, fixed range 2 around the close.
const ATR_BARS: IntradayBar[] = Array.from({ length: 20 }, (_, i) =>
  bar(
    `2026-12-04T09:${String(15 + i).padStart(2, "0")}:00`,
    100 + i,
    101 + i,
    99 + i,
    100 + i,
    1000,
  ),
);

// 40 daily closes each: stock = 100 + 0.8i + pattern, bench = 200 + 0.4i + pattern.
const STOCK_CLOSES: number[] = Array.from({ length: 40 }, (_, i) => 100 + 0.8 * i + (i % 3));
const BENCH_CLOSES: number[] = Array.from({ length: 40 }, (_, i) => 200 + 0.4 * i + (i % 2));

const OPTION_CASES = [
  { label: "atm-call", optionType: "call", S: 100, K: 100, T: 0.25, r: 0.06, sigma: 0.2, q: 0 },
  { label: "atm-put", optionType: "put", S: 100, K: 100, T: 0.25, r: 0.06, sigma: 0.2, q: 0 },
  { label: "itm-call", optionType: "call", S: 100, K: 90, T: 0.5, r: 0.06, sigma: 0.25, q: 0.01 },
  { label: "otm-put", optionType: "put", S: 100, K: 110, T: 0.5, r: 0.06, sigma: 0.3, q: 0 },
  { label: "deep-otm-call", optionType: "call", S: 100, K: 150, T: 0.1, r: 0.06, sigma: 0.15, q: 0 },
] as const;

test("capture TS parity fixtures into tests/golden/fixtures/ts_parity", () => {
  const indicators = {
    generated_by: "vibe-trading/backend/__tests__/captureParityFixtures.test.ts",
    note:
      "W0 T3 capture of current TS outputs over fixed inputs. Sizing/gates/fees " +
      "fixtures are superseded to the end of wave 1 (corrections C11/R9) and are " +
      "intentionally absent.",
    functions: {
      sessionVwap: [{ label: "hand-fixture-with-day-reset", bars: VWAP_BARS, output: sessionVwap(VWAP_BARS) }],
      wilderAtr: [
        { label: "rising-20-bars-period-14", bars: ATR_BARS, period: 14, output: wilderAtr(ATR_BARS, 14) },
        { label: "too-few-bars-period-14", bars: ATR_BARS.slice(0, 13), period: 14, output: wilderAtr(ATR_BARS.slice(0, 13), 14) },
      ],
      olsBeta: [
        {
          label: "forty-closes",
          stockCloses: STOCK_CLOSES,
          benchCloses: BENCH_CLOSES,
          output: olsBeta(STOCK_CLOSES, BENCH_CLOSES),
        },
        {
          label: "too-few-pairs",
          stockCloses: [100, 101],
          benchCloses: [100, 101],
          output: olsBeta([100, 101], [100, 101]),
        },
      ],
    },
  };

  const options = {
    generated_by: "vibe-trading/backend/__tests__/captureParityFixtures.test.ts",
    note: "W0 T3 capture of bsmPriceAndGreeks (Black-Scholes-Merton) over fixed inputs.",
    functions: {
      bsmPriceAndGreeks: OPTION_CASES.map((c) => ({
        label: c.label,
        input: { optionType: c.optionType, S: c.S, K: c.K, T: c.T, r: c.r, sigma: c.sigma, q: c.q },
        output: bsmPriceAndGreeks(c.optionType, c.S, c.K, c.T, c.r, c.sigma, c.q),
      })),
    },
  };

  mkdirSync(OUT_DIR, { recursive: true });
  writeFileSync(new URL("indicators.json", OUT_DIR), JSON.stringify(indicators, null, 2) + "\n");
  writeFileSync(new URL("options.json", OUT_DIR), JSON.stringify(options, null, 2) + "\n");

  assert.ok(Array.isArray(indicators.functions.sessionVwap[0].output));
  assert.equal(indicators.functions.wilderAtr[1].output, null);
  assert.equal(indicators.functions.olsBeta[1].output.beta, null);
  assert.ok(options.functions.bsmPriceAndGreeks.length === OPTION_CASES.length);
});

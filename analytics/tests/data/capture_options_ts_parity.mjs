// Regenerates options_ts_parity.json by running the ORIGINAL pure functions of
// vibe-trading/backend/services/optionsMath.ts under node. Run from the repo root:
//
//   node --experimental-strip-types --no-warnings \
//     analytics/tests/data/capture_options_ts_parity.mjs > analytics/tests/data/options_ts_parity.json
//
// optionsMath.ts imports gateway/marketData (not loadable standalone), so only the source above
// `function finiteNum` (bsm, payoff, compare, surface, diagnose; no external refs) is evaluated.
// Expected values therefore come from the TypeScript, never from the Python port.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const SRC = "vibe-trading/backend/services/optionsMath.ts";
let text = fs.readFileSync(SRC, "utf8");
text = text.slice(0, text.indexOf("function finiteNum")).replace(/^import .*;$/gm, "");
const tmp = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "optmath-")), "optionsMath_pure.ts");
fs.writeFileSync(tmp, text);
const M = await import(pathToFileURL(tmp).href);

const LEGS_A = [
  { option_type: "call", strike: 100, qty: 1 },
  { option_type: "call", strike: 110, qty: -1 },
];
const LEGS_B = [
  { option_type: "put", strike: 95, qty: 1, premium: 2.5 },
  { option_type: "call", strike: 105, qty: -2 },
];
const BASE = { entry_spot: 100, expiry_days: 30, risk_free_rate: 0.06, volatility: 0.25, multiplier: 50, commission_rate: 0.001 };
const OBS = [
  [90, 0.1, 0.3], [100, 0.1, 0.25], [110, 0.1, 0.27], [90, 0.5, 0.28], [100, 0.5, 0.24], [120, 0.5, 0.26],
].map(([strike, time_to_expiry, implied_volatility]) => ({ strike, time_to_expiry, implied_volatility }));
const BAD = [
  [90, 0.1, 0.9], [100, 0.1, 0.1], [110, 0.1, 0.6], [120, 0.3, 0.2],
].map(([strike, time_to_expiry, implied_volatility]) => ({ strike, time_to_expiry, implied_volatility }));
const ob = (strike, time_to_expiry, implied_volatility) => ({ strike, time_to_expiry, implied_volatility });

const out = {
  _generated_by: "analytics/tests/data/capture_options_ts_parity.mjs (node, original optionsMath.ts)",
  payoff_a: M.analyzeOptionsPayoff({ legs: LEGS_A, ...BASE }),
  payoff_b: M.analyzeOptionsPayoff({
    legs: LEGS_B, ...BASE, underlying_qty: -10, spot_points: 41, scenario_iv_values: [0.2, 0.4],
    alternatives: [{ label: "x", legs: LEGS_A }],
  }),
  compare: M.compareOptionsStrategies({
    strategies: [{ name: "A", legs: LEGS_A }, { name: "B", legs: LEGS_B }], baseline_index: 1, ...BASE,
  }),
  surface: M.computeVolatilitySurface({ observations: OBS, spot: 100, strikes: [90, 95, 100, 110], expiries: [0.1, 0.3, 0.5] }),
  diag_ok: M.diagnoseVolatilitySurface({ observations: OBS, spot: 100, risk_free_rate: 0.06, dividend_yield: 0.01 }),
  diag_bad: M.diagnoseVolatilitySurface({ observations: BAD, spot: 100, risk_free_rate: 0.06, dividend_yield: 0 }),
};

// bsm edge cases: puts with q>0, expiry day (T=0), zero vol, floors.
out.bsm = [
  ["put", 100, 105, 0.5, 0.06, 0.3, 0.03], ["put", 100, 95, 0.5, 0.06, 0.3, 0.05], ["put", 100, 100, 1, 0.04, 0.2, 0.08],
  ["call", 100, 100, 0, 0.06, 0.3, 0.02], ["put", 100, 100, 0, 0.06, 0.3, 0.02], ["put", 100, 110, 0, 0.06, 0.3, 0.02],
  ["call", 100, 100, 0.5, 0.06, 0, 0.02], ["put", 100, 105, 0.5, 0.06, 0, 0.02], ["put", 100, 100, 0, 0.06, 0, 0.02],
  ["put", 100, 100, 5e-4, 0.06, 0.3, 0.02], ["call", 100, 100, 0.5, 0.06, 5e-3, 0.02],
].map((args) => ({ args, out: M.bsmPriceAndGreeks(...args) }));

const P = (input) => ({ input, output: M.analyzeOptionsPayoff(input) });
out.payoff_cases = {
  empty_legs_short_underlying: P({ legs: [], ...BASE, underlying_qty: -5 }),
  empty_legs_flat: P({ legs: [], ...BASE }),
  one_day_expiry: P({ legs: LEGS_B, ...BASE, expiry_days: 1 }),
  two_day_expiry: P({ legs: LEGS_B, ...BASE, expiry_days: 2 }),
  breakeven_exact_zero: P({ legs: [], ...BASE, commission_rate: 0, multiplier: 1, underlying_qty: 1, spot_min: 50, spot_max: 150, spot_points: 101 }),
  breakeven_tiny_pnl: P({ legs: [], ...BASE, commission_rate: 0, multiplier: 1, underlying_qty: 0.0001, spot_min: 50, spot_max: 150, spot_points: 101 }),
  rounding_ties: P({ legs: LEGS_A, ...BASE, spot_points: 120.5, expiry_spot_values: [100.125, -100.125, 0.005, 2.675] }),
};

const S = (input) => ({ input, output: M.computeVolatilitySurface(input) });
out.surface_cases = {
  zero_spot: S({ observations: [ob(90, 0.1, 0.3), ob(100, 0.1, 0.25), ob(110, 0.1, 0.27)], spot: 0, strikes: [95, 105], expiries: [0.1] }),
  expiry_floors: S({ observations: [ob(100, 0.1, 0.05), ob(100, 0.5, 0.8)], spot: 100, strikes: [100], expiries: [0, 0.3] }),
  tie_iv: S({ observations: [ob(100, 0.5, 0.0078125)], spot: 100 }),
  tie_key: S({ observations: [ob(0.03125, 0.5, 0.2)], spot: 100, strikes: [0.0313], expiries: [0.5] }),
};

const D = (input) => ({ input, output: M.diagnoseVolatilitySurface(input) });
const DIAG = { spot: 100, risk_free_rate: 0.06, dividend_yield: 0.01 };
const callPx = (k, iv) => M.bsmPriceAndGreeks("call", 100, k, 0.1, 0.06, iv, 0.01).price;
const upper = Math.exp(-0.06 * 0.1) * 1;
const tol = Math.max(1e-4, 100 * 1e-4);
// bisect iv0 (strike 100) so spread(100,101) - target hits `excess`; spread is increasing in iv0.
const solve = (excess, base, lo, hi) => {
  for (let i = 0; i < 200; i++) {
    const mid = (lo + hi) / 2;
    if (callPx(100, mid) - callPx(101, 0.3) - base < excess) lo = mid; else hi = mid;
  }
  return (lo + hi) / 2;
};
const pair = (iv0) => ({ observations: [ob(100, 0.1, iv0), ob(101, 0.1, 0.3)], ...DIAG });
out.diag_cases = {
  upper_inside_tol: D(pair(solve(0.5 * tol, upper, 0.01, 5))),
  upper_outside_tol: D(pair(solve(2 * tol, upper, 0.01, 5))),
  lower_inside_tol: D(pair(solve(-0.5 * tol, 0, 1e-4, 0.3))),
  lower_outside_tol: D(pair(solve(-2 * tol, 0, 1e-4, 0.3))),
  cap_over_50: D({ observations: Array.from({ length: 70 }, (_, i) => ob(50 + 2 * i, 0.25, i % 2 ? 0.9 : 0.1)), ...DIAG }),
};
if (out.diag_cases.cap_over_50.output.total_findings <= 50) throw new Error("cap case must exceed 50 findings");
for (const [k, v] of Object.entries(out.diag_cases)) if (k !== "cap_over_50") console.error(k, v.output.total_findings, v.output.findings.map((f) => f.kind));

out.rounding = {
  toFixed: [[100.125, 2], [-100.125, 2], [0.0078125, 6], [0.03125, 4], [2.675, 2], [1.005, 2], [0.5, 0], [1.45, 1]].map(([x, n]) => [x, n, x.toFixed(n)]),
  round: [120.5, 121.5, 0.5, 2.5, 120.4, 20.5].map((x) => [x, Math.round(x)]),
};
process.stdout.write(JSON.stringify(out));

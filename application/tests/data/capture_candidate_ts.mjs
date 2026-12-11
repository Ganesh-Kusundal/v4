// Capture script for desk_candidate_parity.json: RUNS the TypeScript in
// vibe-trading/backend/services/intradayAnalytics.ts (computeSessionVwapAndOrb)
// and intradayEdge.ts (computeWatchlistGuardrails, computeJournalAnalytics) over
// fixed inputs. Not endorsed as correct, only recorded as the parity oracle.
//   node application/tests/data/capture_candidate_ts.mjs   (needs vibe-trading deps resolvable)
import { writeFileSync } from "node:fs";
import { computeSessionVwapAndOrb } from "../../../vibe-trading/backend/services/intradayAnalytics.ts";
import { computeJournalAnalytics, computeWatchlistGuardrails } from "../../../vibe-trading/backend/services/intradayEdge.ts";

// Bars are IST wall-clock "YYYY-MM-DDTHH:MM:SS"; TS gets epoch ms (IST offset).
const gw = (bars) => bars.map((b) => ({ t: Date.parse(`${b.time}+05:30`), o: b.open, h: b.high, l: b.low, c: b.close, v: b.volume }));
const bar = (min, o, h, l, c, v) => {
  const hh = String(Math.floor(min / 60)).padStart(2, "0");
  const mm = String(min % 60).padStart(2, "0");
  return { time: `2026-12-04T${hh}:${mm}:00`, open: o, high: h, low: l, close: c, volume: v };
};
// 12 rising 5m bars from 09:15; last two carry breakout volume.
function rising(breakoutVol) {
  const out = [];
  let p = 100;
  for (let i = 0; i < 12; i++) {
    out.push(bar(555 + i * 5, p, p + 1, p - 1, p + 0.5, i >= 10 ? breakoutVol : 1000));
    p += 0.5;
  }
  return out;
}
function falling(breakoutVol) {
  const out = [];
  let p = 110;
  for (let i = 0; i < 12; i++) {
    out.push(bar(555 + i * 5, p, p + 1, p - 1, p - 0.5, i >= 10 ? breakoutVol : 1000));
    p -= 0.5;
  }
  return out;
}
function flat() {
  const out = [];
  for (let i = 0; i < 12; i++) out.push(bar(555 + i * 5, 100, 100.2, 99.8, 100 + (i % 2 ? 0.05 : -0.05), 1000));
  return out;
}

const vwapCases = [
  { label: "bullish-high-vol", bars: rising(5000), opts: { orbMinutes: 15, livePrice: 108, targetSessionDate: "2026-12-04" } },
  { label: "bearish-low-vol", bars: falling(500), opts: { orbMinutes: 15, livePrice: 100, targetSessionDate: "2026-12-04" } },
  { label: "choppy-inside", bars: flat(), opts: { orbMinutes: 15, livePrice: 100, targetSessionDate: "2026-12-04" } },
  { label: "orb30-path", bars: rising(5000), opts: { orbMinutes: 30, livePrice: 108, targetSessionDate: "2026-12-04" } },
  { label: "below-vwap-far", bars: falling(5000), opts: { orbMinutes: 15, livePrice: 90, targetSessionDate: "2026-12-04" } },
  { label: "two-bars-null", bars: rising(5000).slice(0, 2), opts: { orbMinutes: 15, livePrice: 108, targetSessionDate: "2026-12-04" } },
];

const cand = (over) => ({
  status: "FINAL_WATCHLIST", sector: "Banking", symbol: "AAA", currentPrice: 200, dayChangePct: 1,
  positionPlan: { capitalAllocationPct: 10, capitalDeployed: 10000, totalCapital: 100000 }, ...over,
});
const guardCases = [
  {
    label: "all-five-alerts",
    candidates: [
      cand({ currentPrice: 40, dayChangePct: 12.34, positionPlan: { capitalAllocationPct: 99.5, capitalDeployed: 150000, totalCapital: 100000 } }),
      cand({ status: "ACTIVE_TRADE", symbol: "BBB", positionPlan: { capitalAllocationPct: 10, capitalDeployed: 10000, totalCapital: 100000 } }),
    ],
  },
  { label: "no-alerts-single", candidates: [cand({})] },
  {
    label: "boundaries-just-under",
    candidates: [
      cand({ currentPrice: 50, dayChangePct: 9.99, positionPlan: { capitalAllocationPct: 99.49, capitalDeployed: 75000, totalCapital: 100000 } }),
      cand({ sector: "IT", symbol: "BBB", positionPlan: { capitalAllocationPct: 0, capitalDeployed: 75000, totalCapital: 100000 } }),
    ],
  },
  {
    label: "combined-over-two-sectors",
    candidates: [
      cand({ positionPlan: { capitalAllocationPct: 0, capitalDeployed: 100000, totalCapital: 100000 } }),
      cand({ sector: "IT", symbol: "BBB", positionPlan: { capitalAllocationPct: 0, capitalDeployed: 60000, totalCapital: 100000 } }),
    ],
  },
  { label: "raw-not-watchlist", candidates: [cand({ status: "RAW", currentPrice: 10, dayChangePct: 20 })] },
];

const entry = (over) => ({
  date: "2026-12-01", symbol: "AAA", sector: "Banking", catalystType: "Sector News", marketSentiment: "Bullish",
  result: "Profit", pnl: 0, processFollowed: true, ...over,
});
const journalCases = [
  {
    label: "mixed",
    entries: [
      entry({ date: "2026-12-02", pnl: 100 }),
      entry({ date: "2026-12-01", result: "Loss", pnl: -50, processFollowed: false }),
      entry({ date: "2026-12-03", result: "No-Trade", pnl: 999 }),
    ],
  },
  { label: "empty", entries: [] },
  {
    label: "wins-only-payoff-null",
    entries: [entry({ pnl: 30 }), entry({ date: "2026-12-02", pnl: 60, catalystType: "None", marketSentiment: "Flat", processFollowed: false })],
  },
  {
    label: "breakeven-counts-trade",
    entries: [entry({ result: "Breakeven", pnl: 0 }), entry({ date: "2026-12-02", result: "Loss", pnl: -200 })],
  },
];

const out = {
  computeSessionVwapAndOrb: vwapCases.map((c) => ({
    label: c.label, bars: c.bars, opts: c.opts,
    output: computeSessionVwapAndOrb(gw(c.bars), c.opts),
  })),
  guardrails: guardCases.map((c) => ({ label: c.label, candidates: c.candidates, output: computeWatchlistGuardrails({ candidates: c.candidates }) })),
  journalAnalytics: journalCases.map((c) => ({ label: c.label, entries: c.entries, output: computeJournalAnalytics(c.entries) })),
};
writeFileSync(new URL("./desk_candidate_parity.json", import.meta.url), JSON.stringify(out, null, 2) + "\n");
console.log("wrote desk_candidate_parity.json");

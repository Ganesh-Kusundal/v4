import { describe, expect, it } from "vitest";
import { diffFields, graphNodes, lowSample, type DiagnosticRow, type RuleSetDto } from "../brain";

const V1: RuleSetDto = {
  strategy_id: "sma_cross", params: { fast: 5, slow: 20 }, side: "both", regime_filter: "off", vwap_side: "off",
  entry_window: ["09:15", "15:00"], gap_max_pct: null, min_rel_volume: null, loss_cooldown_bars: 0,
  time_exit_bars: 0, risk_fraction: "0.01", version: 1,
};
const V2: RuleSetDto = { ...V1, params: { fast: 8, slow: 20 }, vwap_side: "with", entry_window: ["09:30", "15:00"], version: 2 };

const row = (bucket: string, n: number): DiagnosticRow => ({
  dimension: "trend", bucket, n, wins: 3, net_pnl: -900, avg_win: 110, avg_loss: -85, fees: 1400, worst_mae: null,
});

describe("diffFields", () => {
  it("lists only the fields that changed, a parameter as its dotted key, never the version", () => {
    expect(diffFields(V1, V2)).toEqual([
      { field: "params.fast", before: 5, after: 8 },
      { field: "vwap_side", before: "off", after: "with" },
      { field: "entry_window", before: ["09:15", "15:00"], after: ["09:30", "15:00"] },
    ]);
  });

  it("is empty for two versions with the same rules", () => {
    expect(diffFields(V1, { ...V1, version: 7 })).toEqual([]);
  });

  it("compares the decimal-string fields as the strings the backend emits", () => {
    expect(diffFields({ ...V1, gap_max_pct: "1.5" }, { ...V1, gap_max_pct: "1.5", risk_fraction: "0.0100" })).toEqual([
      { field: "risk_fraction", before: "0.01", after: "0.0100" },
    ]);
    expect(diffFields(V1, { ...V1, min_rel_volume: "2.0" })).toEqual([{ field: "min_rel_volume", before: null, after: "2.0" }]);
  });

  it("reports a parameter one side does not have", () => {
    expect(diffFields(V1, { ...V1, params: { fast: 5 } })).toEqual([{ field: "params.slow", before: 20, after: undefined }]);
  });
});

describe("graphNodes", () => {
  it("lays the rule set and the slice's contexts out in six columns", () => {
    const nodes = graphNodes(V2, [row("chop", 12), row("up", 40)]);
    const byColumn = (c: string) => nodes.filter((n) => n.column === c).map((n) => `${n.label}=${n.value ?? ""}`);
    expect(byColumn("factors")).toEqual(["strategy_id=sma_cross", "params.fast=8", "params.slow=20"]);
    expect(byColumn("context")).toEqual(["vwap_side=with", "gap_max_pct=off", "min_rel_volume=off"]);
    expect(byColumn("regime")).toEqual(["regime_filter=off"]);
    expect(byColumn("setup")).toEqual(["side=both", "entry_window=09:30–15:00"]);
    expect(byColumn("execution")).toEqual(["risk_fraction=0.01", "time_exit_bars=0", "loss_cooldown_bars=0"]);
    const actions = nodes.filter((n) => n.column === "action");
    expect(actions.map((n) => [n.label, n.lowSample])).toEqual([["trend: chop", true], ["trend: up", false]]);
    expect(actions[0].row?.n).toBe(12);
  });
});

describe("lowSample", () => {
  it("is true below 30 measured trades", () => {
    expect([lowSample(0), lowSample(29), lowSample(30), lowSample(31)]).toEqual([true, true, false, false]);
  });
});

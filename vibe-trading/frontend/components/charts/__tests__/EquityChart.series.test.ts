import { describe, expect, it } from "vitest";
import { equitySeries } from "../EquityChart";

const pt = (time: string, equity: number, drawdown: number) => ({ time, equity, drawdown });

describe("equitySeries", () => {
  it("uses the server drawdown as sent and computes none itself", () => {
    // equity falls 100 -> 90 but the server says drawdown 0 (e.g. a different peak basis)
    const s = equitySeries([pt("1", 100, 0), pt("2", 90, 0), pt("3", 95, -0.0123)]);
    expect(s.dates).toEqual(["1", "2", "3"]);
    expect(s.equity).toEqual([100, 90, 95]);
    expect(s.drawdown).toEqual(["0.00", "0.00", "-1.23"]);
    expect(s.benchmark).toBeNull();
  });

  it("aligns the benchmark to the equity time axis, null where it has no point", () => {
    const s = equitySeries(
      [pt("1", 100, 0), pt("2", 101, 0), pt("3", 102, 0)],
      [pt("1", 100, 0), pt("3", "103", 0)],
    );
    expect(s.benchmark).toEqual([100, null, 103]);
  });

  it("treats an empty benchmark as none", () => {
    expect(equitySeries([pt("1", 100, 0)], []).benchmark).toBeNull();
  });
});

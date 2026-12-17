import { planFor, revealUpTo, STYLE_PRESETS, tradingDaysOf } from "../backtestStyles";

const form = { strategyId: "bracket_breakout", universe: ["NSE:RELIANCE"], initialCapital: 100000 };

describe("planFor", () => {
  it("intraday plans a 5m run with a 15:00 square-off", () => {
    const body = planFor("intraday", form);
    expect(body.interval).toBe("5m");
    expect(body.window_days).toBe(7);
    expect(body.strategy.id).toBe("bracket_breakout");
    expect(body.strategy.params?.square_off_time).toBe("15:00");
    expect(body.universe).toEqual(["NSE:RELIANCE"]);
    expect(body.initial_capital).toBe(100000);
  });

  it("swing and positional run daily with no square-off", () => {
    const swing = planFor("swing", { ...form, params: { length: 20 } });
    expect(swing.interval).toBe("D");
    expect(swing.window_days).toBe(183);
    expect(swing.strategy.params).toEqual({ length: 20 });
    expect("square_off_time" in (swing.strategy.params ?? {})).toBe(false);
    expect(planFor("positional", form).window_days).toBe(730);
  });

  it("does not mutate the caller's params", () => {
    const params = { length: 5 };
    planFor("intraday", { ...form, params });
    expect(params).toEqual({ length: 5 });
  });

  it("keeps the preset table", () => {
    expect(STYLE_PRESETS.intraday.intervals).toEqual(["1m", "5m", "15m"]);
    expect(STYLE_PRESETS.swing.squareOff).toBeNull();
  });
});

describe("revealUpTo", () => {
  const items = [{ time: 10 }, { time: 20 }, { time: 30 }];
  it("shows nothing before, a prefix between, everything after", () => {
    expect(revealUpTo(items, 5)).toEqual([]);
    expect(revealUpTo(items, 20)).toEqual([{ time: 10 }, { time: 20 }]);
    expect(revealUpTo(items, 99)).toEqual(items);
  });
});

describe("tradingDaysOf", () => {
  it("returns each IST-wall-clock day once, in order", () => {
    const d1 = Date.UTC(2026, 8, 1, 9, 15) / 1000;
    const d2 = Date.UTC(2026, 8, 2, 9, 15) / 1000;
    expect(tradingDaysOf([d2, d1, d1 + 300, d2 + 300])).toEqual(["2026-09-01", "2026-09-02"]);
    expect(tradingDaysOf([])).toEqual([]);
  });
});

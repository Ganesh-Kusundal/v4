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

  it("sets the run window from `from`/`to` in true UTC epoch seconds", () => {
    const now = Date.UTC(2026, 8, 10, 6, 0, 0);
    for (const style of ["intraday", "swing", "positional"] as const) {
      const body = planFor(style, form, now);
      expect(body.to).toBe(Math.floor(now / 1000));
      expect((body.to as number) - (body.from as number)).toBe(STYLE_PRESETS[style].windowDays * 86400);
    }
  });

  it("takes the caller's window and an interval the style allows", () => {
    const body = planFor("intraday", { ...form, interval: "15m", from: 1000, to: 2000 });
    expect(body.interval).toBe("15m");
    expect([body.from, body.to]).toEqual([1000, 2000]);
    // An interval the style does not offer falls back to the preset (no 1m swing run).
    expect(planFor("swing", { ...form, interval: "1m" }).interval).toBe("D");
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
  it("returns each IST day once, in order", () => {
    const d1 = Date.UTC(2026, 8, 1, 3, 45) / 1000; // 09:15 IST
    const d2 = Date.UTC(2026, 8, 2, 3, 45) / 1000;
    expect(tradingDaysOf([d2, d1, d1 + 300, d2 + 300])).toEqual(["2026-09-01", "2026-09-02"]);
    expect(tradingDaysOf([])).toEqual([]);
  });

  it("puts a daily bar stamped 00:00 IST on its own date, not the previous UTC day", () => {
    const midnightIst = Date.UTC(2026, 8, 1, 18, 30) / 1000; // 2026-09-02 00:00 IST
    expect(tradingDaysOf([midnightIst])).toEqual(["2026-09-02"]);
  });
});

import { describe, expect, it } from "vitest";
import { indicatorsExtend, isAppendOrTailUpdate, levelLines, levelsGrow, onlyGrows, overlayValues } from "../CandlestickChart";

const bar = (t: number, close = 10) => ({
  sortKey: t * 1000, time: t as never, rawTime: String(t), open: 10, high: 12, low: 9, close, volume: 5,
});

describe("isAppendOrTailUpdate", () => {
  const prev = [bar(60), bar(120), bar(180)];
  it("is true for one appended bar", () => {
    expect(isAppendOrTailUpdate(prev, [...prev, bar(240)])).toBe(true);
  });
  it("is true for a changed last bar", () => {
    expect(isAppendOrTailUpdate(prev, [prev[0], prev[1], bar(180, 11)])).toBe(true);
  });
  it("is false for a different series, an edited earlier bar, a gap of two bars or a shrink", () => {
    expect(isAppendOrTailUpdate(prev, [bar(61), bar(121), bar(181)])).toBe(false);
    expect(isAppendOrTailUpdate(prev, [prev[0], bar(120, 99), prev[2]])).toBe(false);
    expect(isAppendOrTailUpdate(prev, [...prev, bar(240), bar(300)])).toBe(false);
    expect(isAppendOrTailUpdate(prev, prev.slice(0, 2))).toBe(false);
    expect(isAppendOrTailUpdate([], [bar(60)])).toBe(false);
  });
  it("cannot confuse a different instrument whose single bar has the same timestamp", () => {
    const other = { ...bar(60), open: 500, high: 510, low: 495, close: 505 };
    expect(isAppendOrTailUpdate([bar(60)], [other])).toBe(false);
    expect(isAppendOrTailUpdate([bar(60)], [{ ...bar(60), close: 11, high: 13 }])).toBe(true);
  });
  it("rejects an append that also changed the previous last bar", () => {
    expect(isAppendOrTailUpdate(prev, [prev[0], prev[1], bar(180, 99), bar(240)])).toBe(false);
  });
});

describe("overlayValues (serverIndicatorsOnly)", () => {
  const computed = () => [1, 2, 3];
  it("never falls back to a locally computed average when serverOnly", () => {
    expect(overlayValues(null, true, computed)).toBeNull();
  });
  it("uses the server series whenever it exists", () => {
    expect(overlayValues([7, null], true, computed)).toEqual([7, null]);
  });
  it("computes locally by default (today's behaviour)", () => {
    expect(overlayValues(null, false, computed)).toEqual([1, 2, 3]);
  });
});

describe("levelLines", () => {
  const bars = [bar(60), bar(120), bar(180)];
  it("draws stop and target from the entry bar to the last bar, skipping null levels", () => {
    const lines = levelLines([{ time: 120, stop: 9.5, target: null }, { time: 180, stop: undefined, target: 13 }], bars);
    expect(lines).toEqual([
      { kind: "stop", price: 9.5, from: 120000, to: Infinity, points: [{ time: 120, value: 9.5 }, { time: 180, value: 9.5 }] },
      { kind: "target", price: 13, from: 180000, to: Infinity, points: [{ time: 180, value: 13 }] },
    ]);
  });
  it("ends a level with `until` at that bar", () => {
    const lines = levelLines([{ time: 60, stop: 9, target: 11, until: 120 }], bars);
    expect(lines.map((l) => l.points.map((p) => p.time))).toEqual([[60, 120], [60, 120]]);
    expect(lines[0].to).toBe(120000);
  });
});

describe("levelsGrow", () => {
  it("treats a level gaining or changing `until` as the same entry; other edits are not growth", () => {
    expect(levelsGrow([{ time: 1, stop: 9 }], [{ time: 1, stop: 9, until: 5 }, { time: 6, stop: 8 }])).toBe(true);
    expect(levelsGrow([{ time: 1, stop: 9, until: 5 }], [{ time: 1, stop: 9, until: 7 }])).toBe(true);
    expect(levelsGrow([{ time: 1, stop: 9 }], [{ time: 1, stop: 8 }])).toBe(false);
    expect(levelsGrow([{ time: 1, stop: 9 }, { time: 2, stop: 9 }], [{ time: 1, stop: 9 }])).toBe(false);
  });
});

describe("indicatorsExtend", () => {
  const p = (t: number, v: number) => ({ time: String(t), value: v });
  it("true for the same keys with points appended or the last point revised", () => {
    expect(indicatorsExtend({ a: [p(1, 1)] }, { a: [p(1, 1), p(2, 2)] })).toBe(true);
    expect(indicatorsExtend({ a: [p(1, 1), p(2, 2)] }, { a: [p(1, 1), p(2, 3)] })).toBe(true);
    expect(indicatorsExtend(undefined, undefined)).toBe(true);
  });
  it("false for other keys, a shorter series or an edited earlier point", () => {
    expect(indicatorsExtend({ a: [p(1, 1)] }, { b: [p(1, 1)] })).toBe(false);
    expect(indicatorsExtend({ a: [p(1, 1)] }, { a: [p(1, 1)], b: [] })).toBe(false);
    expect(indicatorsExtend({ a: [p(1, 1), p(2, 2)] }, { a: [p(1, 1)] })).toBe(false);
    expect(indicatorsExtend({ a: [p(1, 1), p(2, 2), p(3, 3)] }, { a: [p(1, 9), p(2, 2), p(3, 3), p(4, 4)] })).toBe(false);
  });
});

describe("onlyGrows", () => {
  it("true when entries are only added, false when one is edited or removed", () => {
    expect(onlyGrows([{ a: 1 }], [{ a: 1 }, { a: 2 }])).toBe(true);
    expect(onlyGrows(undefined, [])).toBe(true);
    expect(onlyGrows([{ a: 1 }], [{ a: 2 }])).toBe(false);
    expect(onlyGrows([{ a: 1 }, { a: 2 }], [{ a: 1 }])).toBe(false);
  });
});

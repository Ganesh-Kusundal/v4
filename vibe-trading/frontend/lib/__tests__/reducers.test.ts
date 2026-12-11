import { describe, expect, it } from "vitest";
import {
  checkSeq,
  reduceAgent,
  reduceBars,
  reduceQuotes,
  type AgentStreamState,
  type BarsState,
  type QuotesState,
  type SeqState,
} from "../reducers";
import type { Envelope } from "../stream";

/** Recorded W3D-envelope stream (live + replay spaces), replayed offline. */
const recorded: Envelope[] = [
  {
    v: 1, stream: "live", seq: 1, type: "quote",
    payload: { type: "quote", instrument: "NSE:RELIANCE", ltp: 2500.5, prev_close: 2480, change_pct: 0.83, volume: 1200 },
  },
  {
    v: 1, stream: "live", seq: 2, type: "bar",
    payload: { type: "bar", instrument: "NSE:RELIANCE", interval: "5m", time: "2026-01-01 09:15:00", open: 2490, high: 2501, low: 2488, close: 2500.5, volume: 900, closed: false },
  },
  {
    v: 1, stream: "live", seq: 3, type: "quote",
    payload: { type: "quote", instrument: "NSE:RELIANCE", ltp: 2510, prev_close: 2480, change_pct: 1.21, volume: 1500 },
  },
  {
    v: 1, stream: "live", seq: 4, type: "bar",
    payload: { type: "bar", instrument: "NSE:RELIANCE", interval: "5m", time: "2026-01-01 09:15:00", open: 2490, high: 2512, low: 2488, close: 2510, volume: 1500, closed: false },
  },
  {
    v: 1, stream: "run:r1", seq: 1, type: "bar",
    payload: { type: "bar", instrument: "NSE:TCS", interval: "5m", time: "2026-01-01 09:15:00", open: 4000, high: 4010, low: 3990, close: 4005, volume: 300, closed: true, run_id: "r1" },
  },
  {
    v: 1, stream: "live", seq: 5, type: "agent.message.delta",
    payload: { type: "agent.message.delta", session_id: "s1", id: 11, data: { text: "answer" } },
  },
];

describe("stream reducers over a recorded stream", () => {
  it("reduces quotes verbatim with server change % (never derived)", () => {
    let state: QuotesState = {};
    for (const env of recorded) state = reduceQuotes(state, env);
    expect(state["NSE:RELIANCE"]).toMatchObject({ ltp: 2510, changePct: 1.21, prevClose: 2480 });
  });

  it("keeps the latest server forming bar per instrument+interval, with no tick folding", () => {
    let state: BarsState = {};
    for (const env of recorded) state = reduceBars(state, env);
    expect(state["NSE:RELIANCE|5m"]).toMatchObject({ close: 2510, high: 2512, closed: false });
    expect(state["NSE:TCS|5m"]).toMatchObject({ close: 4005, closed: true });
  });

  it("tracks per-stream seq and flags a gap (resync)", () => {
    let seqs: SeqState = {};
    for (const env of recorded) {
      const checked = checkSeq(seqs, env);
      seqs = checked.state;
      expect(checked.gap).toBe(false);
    }
    expect(seqs).toEqual({ live: 5, "run:r1": 1 });

    const gapped = checkSeq(seqs, { stream: "live", seq: 9 });
    expect(gapped.gap).toBe(true);
  });

  it("reduces agent envelopes with per-session dedupe", () => {
    let state: AgentStreamState = { lastEventIdBySession: {} };
    const seen: string[] = [];
    for (const env of recorded) {
      const reduced = reduceAgent(state, env);
      state = reduced.state;
      if (reduced.event) seen.push(reduced.event.type);
    }
    expect(seen).toEqual(["text_delta"]);

    const dupe = reduceAgent(state, recorded[5]);
    expect(dupe.duplicate).toBe(true);
    expect(dupe.event).toBeNull();
  });
});

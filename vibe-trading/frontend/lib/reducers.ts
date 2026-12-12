/**
 * Pure reducers over the W3D envelope stream (W4E T3).
 *
 * `reduce(state, envelope)` per stream space. These never compute a trading
 * value: every number stored is a number the server sent in `payload`
 * (change %, forming-bar OHLCV, gate results). A seq gap (or an explicit
 * `resync_required`) is reported to the stream client, which requests a
 * fresh snapshot instead of letting the UI render from a hole.
 */
import type { Envelope } from "./stream";

export type SeqState = Record<string, number>;

/**
 * Advance the per-stream seq cursor. `gap` is true when seq jumps past the
 * next expected value for that space (frames were lost before send, which
 * the server normally signals itself via `resync_required`).
 */
export function checkSeq(
  state: SeqState,
  envelope: Pick<Envelope, "stream" | "seq">,
): { state: SeqState; gap: boolean } {
  if (!envelope.stream || envelope.seq <= 0) return { state, gap: false };
  const prev = state[envelope.stream] ?? 0;
  const gap = prev > 0 && envelope.seq > prev + 1;
  return { state: { ...state, [envelope.stream]: envelope.seq }, gap };
}

function finiteNumber(raw: unknown): number | undefined {
  if (raw === null || raw === undefined || raw === "") return undefined;
  const n = Number(raw);
  return Number.isFinite(n) ? n : undefined;
}

function stringField(raw: unknown): string | undefined {
  return typeof raw === "string" && raw ? raw : undefined;
}

/* ------------------------------------------------------------------ quotes */

export interface LiveQuote {
  instrument: string;
  ltp: number;
  prevClose?: number;
  /** Server-sent change % only — never derived from ltp/prevClose here. */
  changePct?: number;
  volume?: number;
  ts?: number;
  broker?: string;
}

export function quoteFromPayload(payload: Record<string, unknown>): LiveQuote | null {
  const instrument = stringField(payload.instrument) ?? stringField(payload.instrument_id) ?? "";
  const ltp =
    finiteNumber(payload.ltp) ?? finiteNumber(payload.last) ?? finiteNumber(payload.last_price);
  if (!instrument || ltp === undefined) return null;
  return {
    instrument,
    ltp,
    prevClose: finiteNumber(payload.prev_close) ?? finiteNumber(payload.prevClose),
    changePct: finiteNumber(payload.change_pct) ?? finiteNumber(payload.change_1d_pct),
    volume: finiteNumber(payload.volume),
    ts: finiteNumber(payload.ts) ?? finiteNumber(payload.ts_event),
    broker: stringField(payload.broker),
  };
}

export type QuotesState = Record<string, LiveQuote>;

export function reduceQuotes(state: QuotesState, envelope: Envelope): QuotesState {
  if (envelope.type !== "quote") return state;
  const quote = quoteFromPayload(envelope.payload);
  if (!quote) return state;
  return { ...state, [quote.instrument]: quote };
}

/* ------------------------------------------------------------------- bars */

/** A server-sent bar (closed or forming), stored verbatim. */
export interface StreamBar {
  instrument: string;
  interval: string;
  time: string | number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  closed: boolean;
}

export function barFromPayload(payload: Record<string, unknown>): StreamBar | null {
  const instrument = stringField(payload.instrument) ?? stringField(payload.instrument_id) ?? "";
  const open = finiteNumber(payload.open);
  const high = finiteNumber(payload.high);
  const low = finiteNumber(payload.low);
  const close = finiteNumber(payload.close);
  if (!instrument || open === undefined || high === undefined || low === undefined || close === undefined) {
    return null;
  }
  const timeRaw = payload.time ?? payload.timestamp ?? payload.ts;
  return {
    instrument,
    interval: stringField(payload.interval) ?? "",
    time: typeof timeRaw === "string" || typeof timeRaw === "number" ? timeRaw : "",
    open,
    high,
    low,
    close,
    volume: finiteNumber(payload.volume) ?? 0,
    closed: payload.closed === true,
  };
}

export type BarsState = Record<string, StreamBar>;

export function barKey(instrument: string, interval: string): string {
  return `${instrument}|${interval}`;
}

/**
 * Forming candle from stream events: the server sends the forming bar as a
 * `bar` frame with `closed:false`; the reducer keeps the latest frame per
 * instrument+interval verbatim. No tick is ever folded into a candle here.
 */
export function reduceBars(state: BarsState, envelope: Envelope): BarsState {
  if (envelope.type !== "bar") return state;
  const bar = barFromPayload(envelope.payload);
  if (!bar) return state;
  return { ...state, [barKey(bar.instrument, bar.interval)]: bar };
}

/* ------------------------------------------------------------------ agent */

export interface AgentLegacyEvent {
  type: string;
  data: Record<string, unknown>;
}

/**
 * Map one core agent envelope (`agent.<kind>`, payload `{type, session_id,
 * id, data}`) onto the event names the Agent page handles. Pure translation
 * of server fields; no values are computed.
 */
export function agentEnvelopeToLegacyEvent(envelope: Envelope): AgentLegacyEvent | null {
  if (!envelope.type.startsWith("agent.")) return null;
  const kind = envelope.type.slice("agent.".length);
  const data =
    envelope.payload.data && typeof envelope.payload.data === "object"
      ? (envelope.payload.data as Record<string, unknown>)
      : {};
  const sessionId = stringField(envelope.payload.session_id) ?? "";
  switch (kind) {
    case "message.delta":
      return { type: "text_delta", data: { ...data, delta: stringField(data.text) ?? "" } };
    case "tool.started":
      return {
        type: "tool_call",
        data: {
          ...data,
          tool: stringField(data.tool) ?? "",
          call_id: stringField(data.call_id) ?? "",
          arguments: data.args ?? {},
        },
      };
    case "tool.finished":
      return {
        type: "tool_result",
        data: {
          ...data,
          call_id: stringField(data.call_id) ?? "",
          status: stringField(data.status) ?? "",
          preview: stringField(data.error) ?? "",
          elapsed_ms: data.duration_ms,
        },
      };
    // The page ends a turn on the attempt.* names; `turn.done.text` is the
    // stored reply, so it is the answer the page keeps.
    case "turn.done":
      return {
        type: "attempt.completed",
        data: { ...data, summary: stringField(data.text) ?? "", session_id: sessionId },
      };
    case "turn.error": {
      const message = stringField(data.message) ?? "";
      return {
        type: message === "cancelled" ? "attempt.cancelled" : "attempt.failed",
        data: { ...data, error: message, session_id: sessionId },
      };
    }
    case "usage":
      return { type: "llm_usage", data };
    case "run.saved":
      return { type: "run_saved", data };
    case "ui.frame":
      return { type: "ui_frame", data };
    case "session.created":
      return { type: "session.created", data: { ...data, session_id: sessionId } };
    default:
      return { type: kind, data };
  }
}

export interface AgentStreamState {
  lastEventIdBySession: Record<string, number>;
}

/** Dedupe cursor for agent envelopes replayed over both the socket and the
 * POST turn stream: an event id at or below the cursor is a duplicate. */
export function reduceAgent(
  state: AgentStreamState,
  envelope: Envelope,
): { state: AgentStreamState; event: AgentLegacyEvent | null; duplicate: boolean } {
  const legacy = agentEnvelopeToLegacyEvent(envelope);
  if (!legacy) return { state, event: null, duplicate: false };
  const sessionId = stringField(envelope.payload.session_id) ?? "";
  const idRaw = envelope.payload.id;
  const id = typeof idRaw === "number" ? idRaw : typeof idRaw === "string" ? Number(idRaw) : NaN;
  if (!sessionId || !Number.isFinite(id)) return { state, event: legacy, duplicate: false };
  const cursor = state.lastEventIdBySession[sessionId] ?? 0;
  if (id <= cursor) return { state, event: null, duplicate: true };
  return {
    state: { lastEventIdBySession: { ...state.lastEventIdBySession, [sessionId]: id } },
    event: legacy,
    duplicate: false,
  };
}

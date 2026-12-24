/**
 * The one stream connection (W4E T1/T3). The only `WebSocket` site in the
 * frontend.
 *
 * Protocol (W3D): socket `/api/stream?stream=<id>&from_seq=<n>`; every frame is
 * an envelope `{v, stream, seq, type, ts_event, ts_emit, source, payload}`
 * with a per-stream `seq`. Legacy bare fields are mirrored at top level by
 * the server until 4c, so this module normalises each frame to the envelope
 * (payload = the bare frame) and never reads trading values off the mirror.
 *
 * A `resync_required` frame (or a local seq gap) means state was lost:
 * the client asks the server for a fresh tap snapshot with
 * `{type:"snapshot"}` and resets its seq cursors for that stream space.
 */
import { barKey, checkSeq, type SeqState, type StreamBar } from "./reducers";

export interface Envelope {
  v: number;
  stream: string;
  seq: number;
  type: string;
  ts_event?: string | null;
  ts_emit?: string | null;
  source?: string;
  payload: Record<string, unknown>;
}

export function normalizeEnvelope(raw: Record<string, unknown>): Envelope | null {
  const payload =
    raw.payload && typeof raw.payload === "object"
      ? (raw.payload as Record<string, unknown>)
      : raw;
  const stream = typeof raw.stream === "string" ? raw.stream : "";
  const seq = typeof raw.seq === "number" ? raw.seq : 0;
  const type =
    typeof payload.type === "string"
      ? payload.type
      : typeof raw.type === "string"
        ? raw.type
        : "";
  if (!type) return null;
  return {
    v: typeof raw.v === "number" ? raw.v : 1,
    stream,
    seq,
    type,
    ts_event: typeof raw.ts_event === "string" ? raw.ts_event : null,
    ts_emit: typeof raw.ts_emit === "string" ? raw.ts_emit : null,
    source: typeof raw.source === "string" ? raw.source : undefined,
    payload,
  };
}

type Listener = (envelope: Envelope) => void;
/** `delayed`: the socket is open but the server has no tick feed (paper), so
 * prices are last-known values and nothing will stream. */
export type StreamStatus = "connecting" | "live" | "delayed" | "reconnecting" | "idle";
type StatusListener = (status: StreamStatus) => void;

/** Bars the page already holds, so the server builds on them. `time` is the
 * bucket start in true UTC seconds. */
export type SeedBar = Pick<StreamBar, "open" | "high" | "low" | "close" | "volume"> & { time: number };
export type BarSeed = { lastClosed?: SeedBar; currentBucket?: SeedBar };
/** `seed` is called each time a frame is sent, so a re-send is current. */
export type BarSubscription = { instrument: string; interval: string; seed?: () => BarSeed | undefined };

export class StreamClient {
  private ws: WebSocket | null = null;
  private listeners = new Set<Listener>();
  private statusListeners = new Set<StatusListener>();
  private streamId: string | null = null;
  private seqs: SeqState = {};
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private disposed = false;
  private seenAgentIds = new Set<string>();
  /** Instruments the page wants, with how many holders each has. The socket
   * is told only on 0 -> 1 and 1 -> 0, and the whole set is sent again
   * whenever the server starts a stream that does not know it. */
  private wanted = new Map<string, number>();
  /** Bar streams, counted like `wanted`, keyed `instrument|interval`. */
  private wantedBars = new Map<string, BarSubscription & { holders: number }>();
  /** Asked for while nothing could be sent: a resumed stream does not have
   * them. */
  private unsentQuotes = new Set<string>();
  private unsentBars = new Set<string>();
  /** True on a reconnect until `stream_opened` says what the server still
   * has; subscribing before that could send the same bar twice. */
  private holding = false;
  /** Other commands issued while the socket was still opening. */
  private pending: string[] = [];
  /** False once a subscribe ack says the server has no tick feed. */
  private feedLive = true;

  constructor(private urlFactory: () => string) {}

  get status(): StreamStatus {
    if (this.ws?.readyState === WebSocket.OPEN) return this.feedLive ? "live" : "delayed";
    return this.disposed ? "idle" : "connecting";
  }

  on(listener: Listener): () => void {
    this.listeners.add(listener);
    this.ensureConnected();
    return () => {
      this.listeners.delete(listener);
    };
  }

  onStatus(listener: StatusListener): () => void {
    this.statusListeners.add(listener);
    return () => {
      this.statusListeners.delete(listener);
    };
  }

  private emitStatus(status: StreamStatus): void {
    for (const listener of this.statusListeners) listener(status);
  }

  /** Publish a locally-produced envelope (e.g. an agent turn event consumed
   * over the POST SSE stream) to the same subscribers as socket frames. */
  publishLocal(envelope: Envelope): void {
    this.dispatch(envelope);
  }

  private dispatch(envelope: Envelope): void {
    // Agent events also arrive from the server over the socket; dedupe by
    // session+event id so the POST-stream copy and the socket copy agree.
    if (envelope.type.startsWith("agent.")) {
      const sessionId = typeof envelope.payload.session_id === "string" ? envelope.payload.session_id : "";
      const id = envelope.payload.id;
      if (sessionId && (typeof id === "number" || typeof id === "string")) {
        const key = `${sessionId}:${id}`;
        if (this.seenAgentIds.has(key)) return;
        this.seenAgentIds.add(key);
      }
    }
    for (const listener of this.listeners) listener(envelope);
  }

  private ensureConnected(): void {
    if (this.disposed || this.ws || this.reconnectTimer) return;
    this.connect();
  }

  private connect(): void {
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    if (this.disposed || this.ws || typeof window === "undefined") return;
    this.emitStatus(this.attempt === 0 ? "connecting" : "reconnecting");
    const base = this.urlFactory();
    const params = new URLSearchParams();
    if (this.streamId) params.set("stream", this.streamId);
    const lastSeq = this.streamId ? this.seqs[this.streamId] : undefined;
    if (lastSeq) params.set("from_seq", String(lastSeq));
    const query = params.toString();
    const ws = new WebSocket(query ? `${base}?${query}` : base);
    this.ws = ws;
    // A resumed stream still holds its subscriptions on the server; a
    // connection without a stream id starts with none.
    const resuming = this.streamId !== null;
    this.holding = resuming;

    ws.onopen = () => {
      if (this.ws !== ws) return;
      // Pending first: a queued unsubscribe_bars must not undo a later subscribe.
      for (const message of this.pending.splice(0)) ws.send(message);
      if (!resuming) this.resubscribe();
      this.emitStatus(this.status);
    };
    ws.onmessage = (event) => {
      if (this.ws !== ws) return;
      // Reset on a frame, not on open: a server that accepts then drops must still back off.
      this.attempt = 0;
      let raw: Record<string, unknown>;
      try {
        raw = JSON.parse(String(event.data)) as Record<string, unknown>;
      } catch {
        return;
      }
      const envelope = normalizeEnvelope(raw);
      if (!envelope) return;
      if (envelope.stream) this.streamId = this.streamId ?? envelope.stream;
      if (envelope.type === "stream_opened" && typeof envelope.payload.stream === "string") {
        this.streamId = envelope.payload.stream;
        this.holding = false;
        // The server did not know our stream (restart, or the detach grace
        // ran out): it has no subscriptions for us, so send them all again.
        if (envelope.payload.resumed === false) this.resubscribe();
        else {
          this.sendSubscribe([...this.unsentQuotes]);
          this.sendBars([...this.unsentBars]);
        }
      }
      if (envelope.type === "subscribed") {
        const live = (envelope.payload.feed as { live?: unknown } | undefined)?.live;
        if (typeof live === "boolean" && live !== this.feedLive) {
          this.feedLive = live;
          this.emitStatus(this.status);
        }
      }
      const checked = checkSeq(this.seqs, envelope);
      this.seqs = checked.state;
      if (envelope.type === "resync_required" || checked.gap) {
        // Lost frames: drop the cursor for that space and ask for a tap
        // snapshot; the server replays `snapshot_complete` behind it.
        delete this.seqs[envelope.stream];
        this.dispatch(envelope);
        this.send({ type: "snapshot" });
        return;
      }
      this.dispatch(envelope);
    };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null;
      if (this.disposed) return;
      this.attempt += 1;
      this.emitStatus("reconnecting");
      const delay = Math.min(15_000, 1000 * 2 ** (this.attempt - 1));
      this.reconnectTimer = setTimeout(() => this.connect(), delay);
    };
    ws.onerror = () => {
      // onclose handles reconnect.
    };
  }

  private get open(): boolean {
    return this.ws?.readyState === WebSocket.OPEN;
  }

  send(message: Record<string, unknown>): void {
    const text = JSON.stringify(message);
    if (this.open) this.ws!.send(text);
    // Still opening: keep it for onopen instead of dropping it. Bounded, so
    // a socket that never opens cannot grow this without limit.
    else if (!this.disposed && this.pending.length < 100) this.pending.push(text);
  }

  private sendSubscribe(instruments: string[]): void {
    if (!instruments.length || !this.open || this.holding) return;
    for (const id of instruments) this.unsentQuotes.delete(id);
    this.ws!.send(JSON.stringify({ type: "subscribe", instruments, depth: "off", snapshot: true }));
  }

  private resubscribe(): void {
    this.sendSubscribe([...this.wanted.keys()]);
    this.sendBars([...this.wantedBars.keys()]);
  }

  private sendBars(keys: string[]): void {
    if (!keys.length || !this.open || this.holding) return;
    const bars = keys.map((key) => {
      this.unsentBars.delete(key);
      const { instrument, interval, seed } = this.wantedBars.get(key)!;
      return { instrument, interval, seed: seed?.() };
    });
    this.ws!.send(JSON.stringify({ type: "subscribe_bars", bars }));
  }

  subscribe(instruments: string[]): void {
    const fresh: string[] = [];
    for (const id of instruments) {
      const holders = this.wanted.get(id) ?? 0;
      this.wanted.set(id, holders + 1);
      if (holders === 0) {
        fresh.push(id);
        this.unsentQuotes.add(id);
      }
    }
    this.sendSubscribe(fresh);
  }

  unsubscribe(instruments: string[]): void {
    const gone: string[] = [];
    for (const id of instruments) {
      const holders = this.wanted.get(id) ?? 0;
      if (holders <= 1) {
        this.unsentQuotes.delete(id);
        if (this.wanted.delete(id)) gone.push(id);
      } else {
        this.wanted.set(id, holders - 1);
      }
    }
    // `send` queues while the socket is down: a resumed stream still has them.
    if (gone.length) this.send({ type: "unsubscribe", instruments: gone });
  }

  subscribeBars(bars: BarSubscription[]): void {
    const fresh: string[] = [];
    for (const bar of bars) {
      const key = barKey(bar.instrument, bar.interval);
      const held = this.wantedBars.get(key);
      this.wantedBars.set(key, { ...bar, seed: bar.seed ?? held?.seed, holders: (held?.holders ?? 0) + 1 });
      if (!held) {
        fresh.push(key);
        this.unsentBars.add(key);
      }
    }
    this.sendBars(fresh);
  }

  unsubscribeBars(bars: Array<{ instrument: string; interval: string }>): void {
    const gone: Array<{ instrument: string; interval: string }> = [];
    for (const { instrument, interval } of bars) {
      const key = barKey(instrument, interval);
      const held = this.wantedBars.get(key);
      if (!held) continue;
      if (held.holders > 1) held.holders -= 1;
      else {
        this.wantedBars.delete(key);
        this.unsentBars.delete(key);
        gone.push({ instrument, interval });
      }
    }
    if (gone.length) this.send({ type: "unsubscribe_bars", bars: gone });
  }

  subscribeOrders(): void {
    this.send({ type: "subscribe_orders" });
  }

  /* -- replay clock commands (W3D; task 7) -- */
  replayStart(init: {
    instrument: string;
    interval?: string;
    minutes?: number;
    start_time?: number;
    speed?: number;
    paused?: boolean;
  }): void {
    this.send({ type: "replay-start", ...init });
  }

  replayPause(): void {
    this.send({ type: "replay-pause" });
  }

  replayResume(): void {
    this.send({ type: "replay-resume" });
  }

  replayStep(): void {
    this.send({ type: "replay-step" });
  }

  replaySpeed(speed: number): void {
    this.send({ type: "replay-speed", speed });
  }

  replaySeek(seek: { start_time?: number; index?: number; target_index?: number }): void {
    this.send({ type: "replay-seek", ...seek });
  }

  /** W3D stop semantics: the stop command is terminal for the run; the
   * server answers with a sequenced `replay-stopped` control frame which
   * the reducers treat as run end, never as a gap. */
  replayStop(): void {
    this.send({ type: "replay-stop" });
  }

  dispose(): void {
    this.disposed = true;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.ws?.close();
    this.ws = null;
    this.emitStatus("idle");
  }
}

let singleton: StreamClient | null = null;

export function getStreamClient(): StreamClient {
  if (!singleton) {
    singleton = new StreamClient(() => {
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      return `${proto}//${window.location.host}/api/stream`;
    });
  }
  return singleton;
}

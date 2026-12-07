import { useEffect, useMemo, useRef, useState } from "react";
import { withWsAuthTicket } from "../lib/apiAuth";

export interface LiveTickQuote {
  instrument: string;
  ltp: number;
  prevClose?: number;
  changePct?: number;
  volume?: number;
  ts?: number;
  broker?: string;
}

export type LiveSocketStatus = "idle" | "connecting" | "live" | "reconnecting";

export interface UseLiveQuotesOptions {
  enabled?: boolean;
  throttleMs?: number;
}

function toFiniteNumber(raw: unknown): number | undefined {
  if (raw === null || raw === undefined || raw === "") return undefined;
  const n = Number(raw);
  return Number.isFinite(n) ? n : undefined;
}

function parseQuoteFrame(msg: Record<string, unknown>): LiveTickQuote | null {
  const instrument =
    typeof msg.instrument === "string"
      ? msg.instrument
      : typeof msg.instrument_id === "string"
        ? msg.instrument_id
        : "";
  const ltp =
    toFiniteNumber(msg.ltp) ??
    toFiniteNumber(msg.last) ??
    toFiniteNumber(msg.last_price);
  if (!instrument || ltp === undefined) return null;

  const prevClose = toFiniteNumber(msg.prev_close) ?? toFiniteNumber(msg.close);
  let changePct = toFiniteNumber(msg.change_pct) ?? toFiniteNumber(msg.change_1d_pct);
  if (changePct === undefined && prevClose !== undefined && prevClose > 0) {
    changePct = Number((((ltp - prevClose) / prevClose) * 100).toFixed(2));
  }

  return {
    instrument,
    ltp,
    prevClose,
    changePct,
    volume: toFiniteNumber(msg.volume),
    ts: toFiniteNumber(msg.ts) ?? Date.now(),
    broker: typeof msg.broker === "string" ? msg.broker : undefined,
  };
}

export function useLiveQuotes(
  instruments: string[],
  opts: UseLiveQuotesOptions = {},
): {
  quotes: Record<string, LiveTickQuote>;
  status: LiveSocketStatus;
  lastTickAt: number | null;
} {
  const enabled = opts.enabled ?? true;
  const throttleMs = opts.throttleMs ?? 250;

  const normalizedKey = useMemo(() => {
    const uniq = Array.from(
      new Set(instruments.map((s) => s.trim()).filter(Boolean)),
    ).sort();
    return uniq.join("|");
  }, [instruments]);

  const normalizedList = useMemo(
    () => (normalizedKey ? normalizedKey.split("|") : []),
    [normalizedKey],
  );

  const [quotes, setQuotes] = useState<Record<string, LiveTickQuote>>({});
  const [status, setStatus] = useState<LiveSocketStatus>("idle");
  const [lastTickAt, setLastTickAt] = useState<number | null>(null);
  const [visible, setVisible] = useState(() =>
    typeof document === "undefined" ? true : document.visibilityState === "visible",
  );

  const wsRef = useRef<WebSocket | null>(null);
  const activeSubsRef = useRef<Set<string>>(new Set());
  const desiredListRef = useRef<string[]>(normalizedList);
  desiredListRef.current = normalizedList;

  const pendingRef = useRef<Record<string, LiveTickQuote>>({});
  const flushTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (typeof document === "undefined") return;
    const onVis = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);

  // Connect/disconnect socket based on enabled + visibility + non-empty list
  useEffect(() => {
    const active = enabled && visible && normalizedList.length > 0;
    if (!active || typeof window === "undefined") {
      setStatus("idle");
      return;
    }

    let disposed = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;

    const flushPending = () => {
      flushTimerRef.current = null;
      const batch = pendingRef.current;
      const keys = Object.keys(batch);
      if (keys.length === 0) return;
      pendingRef.current = {};
      setQuotes((prev) => ({ ...prev, ...batch }));
      setLastTickAt(Date.now());
    };

    const syncSubscriptions = (ws: WebSocket) => {
      if (ws.readyState !== WebSocket.OPEN) return;
      const desired = new Set(desiredListRef.current);
      const current = activeSubsRef.current;

      const toAdd = Array.from(desired).filter((id) => !current.has(id));
      const toDrop = Array.from(current).filter((id) => !desired.has(id));

      if (toDrop.length > 0) {
        ws.send(JSON.stringify({ op: "unsubscribe", instruments: toDrop }));
        for (const id of toDrop) current.delete(id);
      }
      if (toAdd.length > 0) {
        ws.send(JSON.stringify({ op: "subscribe", instruments: toAdd, mode: "quote" }));
        for (const id of toAdd) current.add(id);
      }
    };

    const connect = async () => {
      if (disposed) return;
      setStatus(attempt === 0 ? "connecting" : "reconnecting");
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      let wsUrl = `${proto}//${window.location.host}/ws/ticks`;
      try {
        wsUrl = await withWsAuthTicket(wsUrl);
      } catch {
        // No stored key (loopback dev mode): connect bare; the relay admits
        // loopback remotes without a ticket. Ticket-mode failures surface as
        // a refused upgrade and the normal reconnect path retries.
      }
      if (disposed) return;
      const ws = new WebSocket(wsUrl);
      wsRef.current = ws;

      ws.onopen = () => {
        if (disposed || wsRef.current !== ws) return;
        attempt = 0;
        activeSubsRef.current.clear();
        setStatus("live");
        syncSubscriptions(ws);
      };

      ws.onmessage = (ev) => {
        if (disposed || wsRef.current !== ws) return;
        let msg: Record<string, unknown>;
        try {
          msg = JSON.parse(String(ev.data)) as Record<string, unknown>;
        } catch {
          return;
        }
        if (msg.op === "quote") {
          const parsed = parseQuoteFrame(msg);
          if (!parsed) return;
          pendingRef.current[parsed.instrument] = parsed;
          if (!flushTimerRef.current) {
            flushTimerRef.current = setTimeout(flushPending, throttleMs);
          }
        }
      };

      ws.onclose = () => {
        if (wsRef.current === ws) {
          wsRef.current = null;
        }
        activeSubsRef.current.clear();
        if (disposed) return;
        attempt += 1;
        setStatus("reconnecting");
        const delay = Math.min(15_000, 1000 * Math.pow(2, attempt - 1));
        reconnectTimer = setTimeout(connect, delay);
      };

      ws.onerror = () => {
        // onclose handles reconnect
      };
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (flushTimerRef.current) {
        clearTimeout(flushTimerRef.current);
        flushTimerRef.current = null;
      }
      pendingRef.current = {};
      const ws = wsRef.current;
      wsRef.current = null;
      activeSubsRef.current.clear();
      if (ws) {
        try {
          ws.close();
        } catch {
          // ignore
        }
      }
    };
    // Only reconnect when enabled/visibility/empty-state flips; instrument list diffs happen below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, visible, normalizedList.length > 0, throttleMs]);

  // Diff subscriptions in-place when instruments change while socket is open
  useEffect(() => {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const desired = new Set(normalizedList);
    const current = activeSubsRef.current;
    const toAdd = normalizedList.filter((id) => !current.has(id));
    const toDrop = Array.from(current).filter((id) => !desired.has(id));

    if (toDrop.length > 0) {
      ws.send(JSON.stringify({ op: "unsubscribe", instruments: toDrop }));
      for (const id of toDrop) current.delete(id);
    }
    if (toAdd.length > 0) {
      ws.send(JSON.stringify({ op: "subscribe", instruments: toAdd, mode: "quote" }));
      for (const id of toAdd) current.add(id);
    }
  }, [normalizedList]);

  return { quotes, status, lastTickAt };
}

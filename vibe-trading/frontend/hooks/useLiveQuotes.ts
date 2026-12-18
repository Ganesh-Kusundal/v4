import { useEffect, useMemo, useRef, useState } from "react";
import { getStreamClient } from "@/lib/stream";
import { reduceQuotes, type LiveQuote, type QuotesState } from "@/lib/reducers";

export type { LiveQuote };
export type LiveTickQuote = LiveQuote;

export type LiveSocketStatus = "idle" | "connecting" | "live" | "delayed" | "reconnecting";

export interface UseLiveQuotesOptions {
  enabled?: boolean;
  throttleMs?: number;
}

/**
 * Live quotes over the one core stream (`/stream`, W3D envelope). Quotes are
 * server values reduced verbatim — change % is never derived here.
 */
export function useLiveQuotes(
  instruments: string[],
  opts: UseLiveQuotesOptions = {},
): {
  quotes: Record<string, LiveQuote>;
  status: LiveSocketStatus;
  lastTickAt: number | null;
} {
  const enabled = opts.enabled ?? true;
  const throttleMs = opts.throttleMs ?? 250;

  const normalizedList = useMemo(() => {
    const uniq = Array.from(new Set(instruments.map((s) => s.trim()).filter(Boolean))).sort();
    return uniq;
  }, [instruments]);

  const normalizedKey = normalizedList.join("|");

  const [quotes, setQuotes] = useState<QuotesState>({});
  const [status, setStatus] = useState<LiveSocketStatus>("idle");
  const [lastTickAt, setLastTickAt] = useState<number | null>(null);
  const [visible, setVisible] = useState(() =>
    typeof document === "undefined" ? true : document.visibilityState === "visible",
  );

  const stateRef = useRef<QuotesState>({});
  const pendingRef = useRef<QuotesState>({});
  const flushTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const subscribedRef = useRef<string[]>([]);

  useEffect(() => {
    if (typeof document === "undefined") return;
    const onVis = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);

  useEffect(() => {
    const active = enabled && visible && normalizedList.length > 0;
    if (!active || typeof window === "undefined") {
      setStatus("idle");
      return;
    }

    const client = getStreamClient();
    const flushPending = () => {
      flushTimerRef.current = null;
      const batch = pendingRef.current;
      if (Object.keys(batch).length === 0) return;
      pendingRef.current = {};
      stateRef.current = { ...stateRef.current, ...batch };
      setQuotes(stateRef.current);
      setLastTickAt(Date.now());
    };

    const offStatus = client.onStatus((s) => {
      setStatus(s === "idle" ? "idle" : s);
    });
    const off = client.on((envelope) => {
      const next = reduceQuotes(stateRef.current, envelope);
      if (next === stateRef.current) return;
      // Only stage quotes for wanted instruments; reducer state stays pure.
      for (const [key, value] of Object.entries(next)) {
        if (value !== stateRef.current[key]) pendingRef.current[key] = value;
      }
      if (!flushTimerRef.current) {
        flushTimerRef.current = setTimeout(flushPending, throttleMs);
      }
    });

    subscribedRef.current = normalizedList;
    client.subscribe(normalizedList);
    // The socket may already be open (another panel opened it): no status
    // event will come, so read where it stands now.
    setStatus(client.status);

    return () => {
      off();
      offStatus();
      client.unsubscribe(subscribedRef.current);
      subscribedRef.current = [];
      if (flushTimerRef.current) {
        clearTimeout(flushTimerRef.current);
        flushTimerRef.current = null;
      }
      pendingRef.current = {};
      setStatus("idle");
    };
    // Reconnect only on enable/visibility flips (stream client owns socket).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, visible, normalizedKey.length > 0, throttleMs]);

  // Diff subscriptions in place when the instrument list changes.
  useEffect(() => {
    if (!enabled) return;
    const client = getStreamClient();
    const current = subscribedRef.current;
    const toAdd = normalizedList.filter((id) => !current.includes(id));
    const toDrop = current.filter((id) => !normalizedList.includes(id));
    if (toDrop.length) client.unsubscribe(toDrop);
    if (toAdd.length) client.subscribe(toAdd);
    subscribedRef.current = normalizedList;
  }, [normalizedList, enabled]);

  return { quotes, status, lastTickAt };
}

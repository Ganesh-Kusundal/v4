/**
 * Agent-stream adapter over the one core stream connection (W4E T1/T3).
 *
 * The public shape is kept for the Agent page (`connect(url, handlers)`),
 * but there is no second connection and no EventSource: core agent events
 * arrive as `agent.<kind>` envelopes on `/stream` (and as the POST turn
 * stream, published locally by the client). `reduceAgent` dedupes by
 * per-session event id and translates kinds to the page's handler names.
 */
import { useCallback, useRef } from "react";
import { getStreamClient } from "@/lib/stream";
import { reduceAgent, type AgentStreamState } from "@/lib/reducers";

type EventHandler = (data: Record<string, unknown>) => void;
type Handlers = Record<string, EventHandler>;

export type SSEStatus = "disconnected" | "connected" | "reconnecting";

interface SSEConfig {
  initialRetryMs?: number;
  maxRetryMs?: number;
  backoffFactor?: number;
  dedupeCapacity?: number;
}

export function useSSE(config?: SSEConfig) {
  void config;
  const handlersRef = useRef<Handlers>({});
  const sessionRef = useRef<string>("");
  const stateRef = useRef<AgentStreamState>({ lastEventIdBySession: {} });
  const unsubscribeRef = useRef<(() => void) | null>(null);
  const statusOffRef = useRef<(() => void) | null>(null);
  const statusRef = useRef<SSEStatus>("disconnected");
  const onStatusChangeRef = useRef<((s: SSEStatus) => void) | null>(null);

  const setStatus = useCallback((s: SSEStatus) => {
    statusRef.current = s;
    onStatusChangeRef.current?.(s);
  }, []);

  const connect = useCallback(
    (url: string, handlers: Handlers) => {
      const match = url.match(/sessions\/([^/?#]+)/);
      const sessionId = match ? decodeURIComponent(match[1]) : "";
      sessionRef.current = sessionId;
      handlersRef.current = handlers;
      unsubscribeRef.current?.();
      statusOffRef.current?.();

      const client = getStreamClient();
      setStatus("reconnecting");
      const offStatus = client.onStatus((s) => {
        if (s === "live") setStatus("connected");
        else if (s === "reconnecting") setStatus("reconnecting");
      });
      const off = client.on((envelope) => {
        if (sessionId) {
          const payloadSession = typeof envelope.payload.session_id === "string" ? envelope.payload.session_id : "";
          if (payloadSession && payloadSession !== sessionId) return;
        }
        const reduced = reduceAgent(stateRef.current, envelope);
        stateRef.current = reduced.state;
        if (!reduced.event) return;
        const handler =
          handlersRef.current[reduced.event.type] ?? handlersRef.current["message"];
        handler?.(reduced.event.data);
      });
      unsubscribeRef.current = off;
      statusOffRef.current = offStatus;
      setStatus(client.status === "live" ? "connected" : "reconnecting");
    },
    [setStatus],
  );

  const disconnect = useCallback(() => {
    unsubscribeRef.current?.();
    unsubscribeRef.current = null;
    statusOffRef.current?.();
    statusOffRef.current = null;
    setStatus("disconnected");
  }, [setStatus]);

  const getStatus = useCallback(() => statusRef.current, []);

  const onStatusChange = useCallback((cb: (s: SSEStatus) => void) => {
    onStatusChangeRef.current = cb;
  }, []);

  return { connect, disconnect, getStatus, onStatusChange };
}

/** Preferred name for new callers; `useSSE` remains as the Agent-page adapter. */
export const useAgentStream = useSSE;

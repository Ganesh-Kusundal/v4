import type http from "node:http";
import type { Duplex } from "node:stream";
import { WebSocket, WebSocketServer } from "ws";
import {
  consumeSseTicket,
  getBffToken,
  getGatewayApiKey,
  getGatewayUrl,
  hasValidBffToken,
  isLoopbackAddress,
  timingSafeEqualStr,
} from "./config.ts";

export interface WsTickRelayOptions {
  path?: string;
  upstreamUrl?: string;
  apiKey?: string;
  /** Override for tests/hosts that inject the BFF token out-of-band. */
  bffToken?: string;
  idleCloseGraceMs?: number;
}

export interface WsTickRelayHandle {
  close: () => void;
  getStats: () => {
    clients: number;
    subscribedInstruments: number;
    upstreamConnected: boolean;
  };
}

function defaultUpstreamWsUrl(): string {
  const base = getGatewayUrl();
  return `${base.replace(/^http/i, "ws")}/v1/stream`;
}

function normalizeInstruments(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    const id = typeof item === "string" ? item.trim() : "";
    if (id && !seen.has(id)) {
      seen.add(id);
      out.push(id);
    }
  }
  return out.slice(0, 500);
}

/**
 * Attach a ref-counted WebSocket tick relay on `/ws/ticks` that multiplexes
 * browser subscriptions onto one upstream `tradex_gateway` `/v1/stream` link.
 */
export function attachWsTickRelay(
  server: http.Server,
  opts: WsTickRelayOptions = {},
): WsTickRelayHandle {
  const mountPath = opts.path ?? "/ws/ticks";
  const idleGraceMs = opts.idleCloseGraceMs ?? 10_000;
  const wss = new WebSocketServer({ noServer: true });

  const clientSubs = new Map<WebSocket, Set<string>>();
  const refCounts = new Map<string, number>();
  const lastQuotes = new Map<string, Record<string, unknown>>();

  let upstream: WebSocket | null = null;
  let upstreamReady = false;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let idleTimer: ReturnType<typeof setTimeout> | null = null;
  let reconnectAttempt = 0;
  let closed = false;

  const safeSend = (ws: WebSocket, payload: Record<string, unknown>) => {
    if (ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    }
  };

  const clearIdleTimer = () => {
    if (idleTimer) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  };

  const clearReconnectTimer = () => {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  };

  const scheduleIdleClose = () => {
    clearIdleTimer();
    if (refCounts.size > 0 || !upstream) return;
    idleTimer = setTimeout(() => {
      idleTimer = null;
      if (refCounts.size === 0 && upstream) {
        try {
          upstream.close();
        } catch {
          // ignore close errors
        }
        upstream = null;
        upstreamReady = false;
      }
    }, idleGraceMs);
  };

  const sendUpstream = (payload: Record<string, unknown>) => {
    if (upstream && upstreamReady && upstream.readyState === WebSocket.OPEN) {
      upstream.send(JSON.stringify(payload));
    }
  };

  const ensureUpstream = () => {
    if (closed || upstream || refCounts.size === 0) return;
    clearReconnectTimer();
    clearIdleTimer();

    const baseWs = opts.upstreamUrl ?? defaultUpstreamWsUrl();
    const key = opts.apiKey ?? getGatewayApiKey();
    const sep = baseWs.includes("?") ? "&" : "?";
    const targetUrl = key ? `${baseWs}${sep}api_key=${encodeURIComponent(key)}` : baseWs;

    const ws = new WebSocket(targetUrl, key ? { headers: { "x-api-key": key, Authorization: `Bearer ${key}` } } : undefined);
    upstream = ws;
    upstreamReady = false;

    ws.on("open", () => {
      if (closed || upstream !== ws) return;
      upstreamReady = true;
      reconnectAttempt = 0;
      const allInstruments = Array.from(refCounts.keys());
      if (allInstruments.length > 0) {
        sendUpstream({ op: "subscribe", instruments: allInstruments, mode: "quote" });
      }
      for (const client of clientSubs.keys()) {
        safeSend(client, { op: "status", upstream: "connected", instruments: allInstruments.length });
      }
    });

    ws.on("message", (raw) => {
      if (closed || upstream !== ws) return;
      let parsed: Record<string, unknown>;
      try {
        parsed = JSON.parse(String(raw)) as Record<string, unknown>;
      } catch {
        return;
      }
      if (parsed.op === "quote") {
        const instrument =
          typeof parsed.instrument === "string"
            ? parsed.instrument
            : typeof parsed.instrument_id === "string"
              ? parsed.instrument_id
              : "";
        if (!instrument) return;
        lastQuotes.set(instrument, parsed);
        for (const [client, subs] of clientSubs.entries()) {
          if (subs.has(instrument)) {
            safeSend(client, parsed);
          }
        }
      }
    });

    const handleDisconnect = () => {
      if (upstream !== ws) return;
      upstream = null;
      upstreamReady = false;
      if (closed || refCounts.size === 0) return;

      reconnectAttempt += 1;
      const delay = Math.min(15_000, 1000 * Math.pow(2, reconnectAttempt - 1));
      for (const client of clientSubs.keys()) {
        safeSend(client, { op: "status", upstream: "reconnecting", attempt: reconnectAttempt });
      }
      clearReconnectTimer();
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        ensureUpstream();
      }, delay);
    };

    ws.on("close", handleDisconnect);
    ws.on("error", () => {
      // close event handles reconnect
    });
  };

  const subscribeClient = (client: WebSocket, instruments: string[]) => {
    const subs = clientSubs.get(client);
    if (!subs) return;
    const newlyNeeded: string[] = [];

    for (const id of instruments) {
      if (subs.has(id)) continue;
      subs.add(id);
      const prev = refCounts.get(id) ?? 0;
      refCounts.set(id, prev + 1);
      if (prev === 0) {
        newlyNeeded.push(id);
      }
      const cached = lastQuotes.get(id);
      if (cached) {
        safeSend(client, cached);
      }
    }

    if (refCounts.size > 0) {
      clearIdleTimer();
      if (!upstream) {
        ensureUpstream();
      } else if (newlyNeeded.length > 0) {
        sendUpstream({ op: "subscribe", instruments: newlyNeeded, mode: "quote" });
      }
    }

    safeSend(client, {
      op: "ack",
      subscribed: Array.from(subs),
      upstream: upstreamReady ? "connected" : "connecting",
    });
  };

  const unsubscribeClient = (client: WebSocket, instruments?: string[]) => {
    const subs = clientSubs.get(client);
    if (!subs) return;
    const targets = instruments && instruments.length > 0 ? instruments : Array.from(subs);
    const dropped: string[] = [];

    for (const id of targets) {
      if (!subs.delete(id)) continue;
      const prev = refCounts.get(id) ?? 0;
      if (prev <= 1) {
        refCounts.delete(id);
        dropped.push(id);
      } else {
        refCounts.set(id, prev - 1);
      }
    }

    if (dropped.length > 0) {
      sendUpstream({ op: "unsubscribe", instruments: dropped });
    }
    if (refCounts.size === 0) {
      scheduleIdleClose();
    }
  };

  wss.on("connection", (client) => {
    clientSubs.set(client, new Set());
    safeSend(client, { op: "status", upstream: upstreamReady ? "connected" : "idle" });

    client.on("message", (raw) => {
      let msg: Record<string, unknown>;
      try {
        msg = JSON.parse(String(raw)) as Record<string, unknown>;
      } catch {
        safeSend(client, { op: "error", code: "invalid_json" });
        return;
      }

      if (msg.op === "ping") {
        safeSend(client, { op: "pong", ts: Date.now() });
        return;
      }
      if (msg.op === "subscribe") {
        subscribeClient(client, normalizeInstruments(msg.instruments));
        return;
      }
      if (msg.op === "unsubscribe") {
        const list = msg.instruments ? normalizeInstruments(msg.instruments) : undefined;
        unsubscribeClient(client, list);
      }
    });

    client.on("close", () => {
      unsubscribeClient(client);
      clientSubs.delete(client);
    });
  });

  const denyUpgrade = (socket: Duplex, status: number, reason: string) => {
    try {
      socket.write(`HTTP/1.1 ${status} ${reason}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`);
    } catch {
      // socket already gone
    }
    socket.destroy();
  };

  /**
   * Upgrade auth (Inc5 / X4; I1 tightened): when a BFF token is configured,
   * require a valid Bearer/`x-bff-token` header or a single-use `?ticket=`
   * SSE ticket. The raw token is NEVER accepted in the query string (URLs
   * land in logs/proxies; reusable query credentials leak). When no token
   * is configured, only loopback remotes upgrade. A present Origin must be
   * same-host.
   */
  const isUpgradeAuthorized = (req: http.IncomingMessage, url: URL): boolean => {
    const origin = req.headers.origin;
    if (typeof origin === "string" && origin.trim()) {
      let originHost = "";
      try {
        originHost = new URL(origin).host;
      } catch {
        return false;
      }
      const hostHeader = req.headers.host ?? "";
      if (originHost !== hostHeader) return false;
    }
    const expected = opts.bffToken ?? getBffToken();
    if (!expected) {
      return isLoopbackAddress(req.socket.remoteAddress);
    }
    if (hasValidBffToken(req)) return true;
    // Covers an out-of-band opts.bffToken override (hasValidBffToken reads env only).
    const authz = req.headers.authorization;
    const bearer = typeof authz === "string" && authz.startsWith("Bearer ") ? authz.slice("Bearer ".length).trim() : "";
    const presented = bearer || (typeof req.headers["x-bff-token"] === "string" ? req.headers["x-bff-token"] : "");
    if (presented && timingSafeEqualStr(presented, expected)) return true;
    const ticket = url.searchParams.get("ticket");
    if (ticket && consumeSseTicket(ticket)) return true;
    return false;
  };

  const onUpgrade = (req: http.IncomingMessage, socket: Duplex, head: Buffer) => {
    let parsed: URL;
    try {
      parsed = new URL(req.url ?? "", "http://localhost");
    } catch {
      return;
    }
    if (parsed.pathname !== mountPath) return;
    if (!isUpgradeAuthorized(req, parsed)) {
      denyUpgrade(socket, 401, "Unauthorized");
      return;
    }
    wss.handleUpgrade(req, socket, head, (ws) => {
      wss.emit("connection", ws, req);
    });
  };

  server.on("upgrade", onUpgrade);

  return {
    close: () => {
      closed = true;
      clearIdleTimer();
      clearReconnectTimer();
      server.off("upgrade", onUpgrade);
      for (const client of clientSubs.keys()) {
        try {
          client.close();
        } catch {
          // ignore
        }
      }
      clientSubs.clear();
      refCounts.clear();
      if (upstream) {
        try {
          upstream.close();
        } catch {
          // ignore
        }
        upstream = null;
      }
      wss.close();
    },
    getStats: () => ({
      clients: clientSubs.size,
      subscribedInstruments: refCounts.size,
      upstreamConnected: upstreamReady,
    }),
  };
}

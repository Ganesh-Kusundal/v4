import { safeGet, safeRemove, safeSet } from "@/lib/storage";

const STORAGE_KEY = "vibe_trading_api_auth_key";

/**
 * BFF token model (Inc5 / X4, single-operator):
 * - The operator stores the shared secret once (Settings page); it is sent as
 *   `Authorization: Bearer <token>` on API calls (`authHeaders`, merged
 *   centrally in api.ts `request()`). The backend checks it against
 *   `BFF_TOKEN` / `TRADEX_BFF_TOKEN` when configured.
 * - No token stored/configured = loopback dev mode: the backend only allows
 *   loopback remotes and warns at startup; non-loopback binds fail fast.
 * - EventSource/WS cannot send headers, so callers exchange the stored key
 *   for a single-use SSE ticket (below) or append it as `?ticket=` on the
 *   WS relay URL. The raw key never goes in a URL for SSE.
 */
export function getApiAuthKey(): string {
  return safeGet(STORAGE_KEY) || "";
}

export function setApiAuthKey(value: string): void {
  const trimmed = value.trim();
  if (trimmed) {
    safeSet(STORAGE_KEY, trimmed);
  } else {
    safeRemove(STORAGE_KEY);
  }
}

export function authHeaders(): Record<string, string> {
  const key = getApiAuthKey();
  return key ? { Authorization: `Bearer ${key}` } : {};
}

/**
 * Append a short-lived, single-use SSE ticket to an EventSource URL.
 *
 * A browser `EventSource` cannot set an `Authorization` header, so we exchange
 * the stored API key (sent in a header on this POST) for a one-shot ticket via
 * `POST /auth/sse-ticket`, then open the stream with `?ticket=`. This keeps the
 * long-lived key out of URLs, browser history, and proxy/access logs.
 *
 * When no key is stored the backend is in loopback dev mode (auth bypassed), so
 * the URL is returned unchanged and no ticket round-trip is made. Tickets are
 * single-use: every connect/reconnect must mint a fresh one, so callers invoke
 * this per connection attempt rather than caching the result.
 */
export async function withAuthTicket(url: string): Promise<string> {
  const key = getApiAuthKey();
  if (!key) return url;
  const res = await fetch("/auth/sse-ticket", {
    method: "POST",
    headers: authHeaders(),
  });
  if (!res.ok) {
    throw new Error(`Failed to obtain SSE ticket (HTTP ${res.status})`);
  }
  const data: unknown = await res.json();
  const ticket = (data as { ticket?: unknown } | null)?.ticket;
  if (typeof ticket !== "string" || !ticket) {
    throw new Error("SSE ticket response missing ticket");
  }
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}ticket=${encodeURIComponent(ticket)}`;
}

/**
 * URL for the `/ws/ticks` relay. Browsers cannot set WS upgrade headers, so
 * when a key is stored we mint a single-use ticket and pass `?ticket=`
 * (same flow as SSE); loopback dev mode connects without one.
 */
export async function withWsAuthTicket(url: string): Promise<string> {
  return withAuthTicket(url);
}

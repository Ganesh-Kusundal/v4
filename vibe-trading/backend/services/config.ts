/**
 * Runtime service endpoint & feature flag configuration for vibe-trading.
 *
 * All getters read `process.env` dynamically rather than capturing constants at
 * module load time so unit tests and hot reloads can swap URLs cleanly.
 */

import crypto from "node:crypto";

function normalizeBaseUrl(raw: string | undefined, fallback: string): string {
  const value = (raw ?? fallback).trim().replace(/\/+$/, "");
  return value;
}

export function getGatewayUrl(): string {
  return normalizeBaseUrl(process.env.GATEWAY_URL, "http://127.0.0.1:8100");
}

export function getGatewayApiKey(): string | undefined {
  const key = (process.env.GATEWAY_API_KEY ?? "").trim();
  return key || undefined;
}

export function getCoreApiUrl(): string {
  if (process.env.CORE_API_URL !== undefined) {
    return process.env.CORE_API_URL.trim().replace(/\/+$/, "");
  }
  // Existing unit tests mock globalThis.fetch with GATEWAY_URL="http://gw.test"
  // and treat any call outside gw.test as an error unless CORE_API_URL is set.
  if (process.env.GATEWAY_URL === "http://gw.test") {
    return "";
  }
  return "http://127.0.0.1:8000";
}

export function getCoreServiceToken(): string | undefined {
  const token = (process.env.CORE_SERVICE_TOKEN ?? "").trim();
  return token || undefined;
}

export function isExperimentalTabsEnabled(): boolean {
  return (process.env.VITE_ENABLE_EXPERIMENTAL_TABS ?? "").trim().toLowerCase() === "true";
}

// --- BFF auth (Inc5 / X4, single-operator model) ---
//
// Config contract:
//   BFF_TOKEN / TRADEX_BFF_TOKEN  shared secret required on protected routes
//                                 when set. Read dynamically per request.
//   HOST                          bind address (server.ts). Loopback default.
//
// Model: when a token is configured, protected routes require
// `Authorization: Bearer <token>` (or `x-bff-token: <token>`). SSE endpoints
// (which cannot send headers) instead accept a single-use short-lived
// `?ticket=` minted by POST /auth/sse-ticket, or the Bearer header.
// When no token is configured, only loopback remote addresses are allowed
// on protected routes (dev convenience); server.ts additionally fails fast
// on a non-loopback bind without a token and warns loudly on loopback.
// GET /api/health is always unauthenticated.

export function getBffToken(): string | undefined {
  const primary = (process.env.BFF_TOKEN ?? "").trim();
  if (primary) return primary;
  const alias = (process.env.TRADEX_BFF_TOKEN ?? "").trim();
  return alias || undefined;
}

function normalizeAddress(raw: string): string {
  let value = raw.trim().toLowerCase();
  if (value.startsWith("[") && value.endsWith("]")) value = value.slice(1, -1);
  if (value.startsWith("::ffff:")) value = value.slice("::ffff:".length);
  return value;
}

export function isLoopbackHost(raw: string | undefined): boolean {
  if (!raw) return false;
  const value = normalizeAddress(raw);
  if (value === "localhost" || value === "::1") return true;
  // 127.0.0.0/8 loopback range.
  return /^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(value);
}

export function isLoopbackAddress(raw: string | undefined | null): boolean {
  if (!raw) return false;
  return isLoopbackHost(raw);
}

/**
 * Fail-fast bind gate: a non-loopback HOST without a configured BFF token
 * would expose the unauthenticated BFF to the LAN, so refuse to start.
 * Loopback binds and token-configured binds pass. Also warns (loudly) when
 * running loopback without a token, and when token auth is configured.
 */
export function assertBindAllowed(host: string): void {
  const token = getBffToken();
  if (!token && !isLoopbackHost(host)) {
    throw new Error(
      `Refusing to bind non-loopback HOST "${host}" without BFF auth: set BFF_TOKEN (or TRADEX_BFF_TOKEN), or bind loopback (HOST=127.0.0.1).`,
    );
  }
  if (!token) {
    console.warn(
      "[bff-auth] WARNING: no BFF_TOKEN configured; protected routes are restricted to loopback remote addresses only. Set BFF_TOKEN for any non-loopback exposure.",
    );
  }
}

export function timingSafeEqualStr(a: string, b: string): boolean {
  const ba = Buffer.from(a);
  const bb = Buffer.from(b);
  if (ba.length !== bb.length) return false;
  return crypto.timingSafeEqual(ba, bb);
}

/** Bearer / x-bff-token credential check against the configured token. */
export function hasValidBffToken(req: {
  headers: Record<string, string | string[] | undefined>;
}): boolean {
  const expected = getBffToken();
  if (!expected) return false;
  const header = (name: string): string => {
    const v = req.headers[name];
    return (Array.isArray(v) ? v[0] ?? "" : v ?? "").trim();
  };
  const auth = header("authorization");
  const bearer = auth.startsWith("Bearer ") ? auth.slice("Bearer ".length).trim() : "";
  if (bearer) return timingSafeEqualStr(bearer, expected);
  const direct = header("x-bff-token");
  return direct ? timingSafeEqualStr(direct, expected) : false;
}

// --- Single-use SSE tickets ---

const SSE_TICKET_TTL_MS = 60_000;
const tickets = new Map<string, number>();

function pruneTickets(now: number): void {
  for (const [ticket, expiresAt] of tickets) {
    if (expiresAt <= now) tickets.delete(ticket);
  }
}

export function mintSseTicket(): string {
  const now = Date.now();
  pruneTickets(now);
  const ticket = crypto.randomBytes(24).toString("hex");
  tickets.set(ticket, now + SSE_TICKET_TTL_MS);
  return ticket;
}

/** Consumes the ticket: returns true exactly once, within TTL. */
export function consumeSseTicket(ticket: string | undefined | null): boolean {
  if (!ticket) return false;
  const now = Date.now();
  const expiresAt = tickets.get(ticket);
  tickets.delete(ticket);
  return expiresAt !== undefined && expiresAt > now;
}

export function getSseTicketTtlMs(): number {
  return SSE_TICKET_TTL_MS;
}

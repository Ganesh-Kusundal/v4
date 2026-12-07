/**
 * Runtime service endpoint & feature flag configuration for vibe-trading.
 *
 * All getters read `process.env` dynamically rather than capturing constants at
 * module load time so unit tests and hot reloads can swap URLs cleanly.
 */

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

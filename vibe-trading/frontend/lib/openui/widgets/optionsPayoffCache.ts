import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import {
  MAX_OPTION_LEGS,
  type OptionLeg,
  type OptionsPayoffRequest,
  type OptionsPayoffResponse,
} from "@/lib/options";

const DEBOUNCE_MS = 120;
const MAX_CACHE_ENTRIES = 40;

export interface OptionsPayoffCacheInput {
  underlying: unknown;
  spot: unknown;
  expiryDays: unknown;
  legs: unknown;
  spotShiftPct?: unknown;
  ivShiftPct?: unknown;
}

export interface OptionsPayoffState {
  data: OptionsPayoffResponse | null;
  loading: boolean;
  error: string | null;
  unavailableReason: string | null;
  underlying: string;
  effectiveSpot: number;
  expiryDays: number;
  volatility: number;
  legs: OptionLeg[];
}

interface PayoffComputation {
  valid: boolean;
  unavailableReason: string | null;
  underlying: string;
  effectiveSpot: number;
  expiryDays: number;
  volatility: number;
  legs: OptionLeg[];
  request: OptionsPayoffRequest | null;
  key: string;
}

type CacheResult = {
  data: OptionsPayoffResponse | null;
  error: string | null;
};

type Listener = (result: CacheResult) => void;

interface PendingEntry {
  request: OptionsPayoffRequest;
  listeners: Set<Listener>;
  timer: ReturnType<typeof setTimeout> | null;
  controller: AbortController | null;
}

const payoffCache = new Map<string, OptionsPayoffResponse>();
const pendingRequests = new Map<string, PendingEntry>();

function getCached(key: string): OptionsPayoffResponse | undefined {
  const hit = payoffCache.get(key);
  if (!hit) return undefined;
  // Refresh LRU order on read.
  payoffCache.delete(key);
  payoffCache.set(key, hit);
  return hit;
}

function setCached(key: string, value: OptionsPayoffResponse): void {
  if (payoffCache.has(key)) {
    payoffCache.delete(key);
  } else if (payoffCache.size >= MAX_CACHE_ENTRIES) {
    const oldestKey = payoffCache.keys().next().value;
    if (oldestKey !== undefined) payoffCache.delete(oldestKey);
  }
  payoffCache.set(key, value);
}

export function clearOptionsPayoffCache(): void {
  payoffCache.clear();
  for (const entry of pendingRequests.values()) {
    if (entry.timer !== null) clearTimeout(entry.timer);
    entry.controller?.abort();
  }
  pendingRequests.clear();
}

export function normalizePayoffLegs(rawLegs: unknown): OptionLeg[] {
  if (!Array.isArray(rawLegs)) return [];
  const normalized: OptionLeg[] = [];
  for (const raw of rawLegs) {
    if (!raw || typeof raw !== "object") continue;
    const item = raw as Record<string, unknown>;
    const rawType = typeof item.option_type === "string" ? item.option_type.trim().toLowerCase() : "";
    if (rawType !== "call" && rawType !== "put") continue;
    const strike = Number(item.strike);
    const qty = Math.trunc(Number(item.qty));
    if (!Number.isFinite(strike) || strike <= 0) continue;
    if (!Number.isFinite(qty) || qty === 0) continue;

    let premium: number | undefined;
    if (item.premium !== undefined && item.premium !== null && item.premium !== "") {
      const parsedPremium = Number(item.premium);
      if (Number.isFinite(parsedPremium) && parsedPremium >= 0) {
        premium = parsedPremium;
      }
    }

    normalized.push({
      option_type: rawType,
      strike,
      qty,
      ...(premium !== undefined ? { premium } : {}),
    });
    if (normalized.length >= MAX_OPTION_LEGS) break;
  }
  return normalized;
}

function buildPayoffComputation(input: OptionsPayoffCacheInput): PayoffComputation {
  const underlying =
    typeof input.underlying === "string" && input.underlying.trim()
      ? input.underlying.trim()
      : "Option";
  const spot = Number(input.spot);
  const expiryDays = Number(input.expiryDays);
  const rawSpotShift = Number(input.spotShiftPct);
  const rawIvShift = Number(input.ivShiftPct);
  const spotShiftPct = Number.isFinite(rawSpotShift) ? rawSpotShift : 0;
  const ivShiftPct = Number.isFinite(rawIvShift) ? rawIvShift : 0;

  const effectiveSpot =
    Number.isFinite(spot) && spot > 0
      ? Math.max(0.01, spot * (1 + spotShiftPct / 100))
      : 0;
  const volatility = Math.max(0.02, Math.min(3.0, 0.30 + ivShiftPct / 100));
  const legs = normalizePayoffLegs(input.legs);

  let unavailableReason: string | null = null;
  if (!Number.isFinite(spot) || spot <= 0) {
    unavailableReason = "Underlying spot price must be greater than zero.";
  } else if (!Number.isFinite(expiryDays) || expiryDays < 0) {
    unavailableReason = "Days to expiry must be zero or greater.";
  } else if (legs.length === 0) {
    unavailableReason = "At least one valid option leg is required.";
  }

  if (unavailableReason) {
    return {
      valid: false,
      unavailableReason,
      underlying,
      effectiveSpot,
      expiryDays: Number.isFinite(expiryDays) ? expiryDays : 0,
      volatility,
      legs,
      request: null,
      key: "",
    };
  }

  const request: OptionsPayoffRequest = {
    label: underlying,
    entry_spot: effectiveSpot,
    expiry_days: expiryDays,
    volatility,
    legs: legs.map((leg) => ({
      option_type: leg.option_type,
      strike: leg.strike,
      qty: leg.qty,
      ...(leg.premium !== undefined ? { premium: leg.premium } : {}),
    })),
  };

  return {
    valid: true,
    unavailableReason: null,
    underlying,
    effectiveSpot,
    expiryDays,
    volatility,
    legs,
    request,
    key: JSON.stringify(request),
  };
}

function startFetch(key: string, entry: PendingEntry): void {
  entry.timer = null;
  if (entry.listeners.size === 0 || pendingRequests.get(key) !== entry) return;

  const controller = new AbortController();
  entry.controller = controller;

  void api
    .analyzeOptionsPayoff(entry.request, controller.signal)
    .then((response) => {
      if (controller.signal.aborted || pendingRequests.get(key) !== entry) return;
      setCached(key, response);
      pendingRequests.delete(key);
      for (const listener of entry.listeners) {
        listener({ data: response, error: null });
      }
    })
    .catch((err: unknown) => {
      if (controller.signal.aborted || pendingRequests.get(key) !== entry) return;
      pendingRequests.delete(key);
      const message =
        err instanceof Error && err.message ? err.message : "Failed to compute options payoff.";
      for (const listener of entry.listeners) {
        listener({ data: null, error: message });
      }
    });
}

function subscribePayoff(
  key: string,
  request: OptionsPayoffRequest,
  listener: Listener,
): () => void {
  let entry = pendingRequests.get(key);
  if (!entry) {
    entry = {
      request,
      listeners: new Set(),
      timer: null,
      controller: null,
    };
    pendingRequests.set(key, entry);
  }
  entry.listeners.add(listener);

  if (entry.timer === null && entry.controller === null) {
    const target = entry;
    entry.timer = setTimeout(() => startFetch(key, target), DEBOUNCE_MS);
  }

  return () => {
    const current = pendingRequests.get(key);
    if (!current) return;
    current.listeners.delete(listener);
    if (current.listeners.size === 0) {
      if (current.timer !== null) clearTimeout(current.timer);
      current.controller?.abort();
      pendingRequests.delete(key);
    }
  };
}

export function useOptionsPayoff(input: OptionsPayoffCacheInput): OptionsPayoffState {
  const computed = buildPayoffComputation(input);
  const { key, valid, request } = computed;

  // Keep a stable reference to the request for the current canonical key.
  const stableRequest = useMemo(() => request, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  const cached = valid && key ? getCached(key) ?? null : null;

  const [asyncResult, setAsyncResult] = useState<{
    key: string;
    data: OptionsPayoffResponse | null;
    error: string | null;
  } | null>(null);

  useEffect(() => {
    if (!valid || !key || !stableRequest) return;
    if (getCached(key)) return;

    let active = true;
    const unsubscribe = subscribePayoff(key, stableRequest, (result) => {
      if (!active) return;
      setAsyncResult({ key, data: result.data, error: result.error });
    });

    return () => {
      active = false;
      unsubscribe();
    };
  }, [key, valid, stableRequest]);

  const matchedAsync = asyncResult && asyncResult.key === key ? asyncResult : null;
  const data = cached ?? matchedAsync?.data ?? null;
  const error = cached ? null : matchedAsync?.error ?? null;
  const loading = Boolean(valid && key && !data && !error);

  return {
    data,
    loading,
    error,
    unavailableReason: computed.unavailableReason,
    underlying: computed.underlying,
    effectiveSpot: computed.effectiveSpot,
    expiryDays: computed.expiryDays,
    volatility: computed.volatility,
    legs: computed.legs,
  };
}

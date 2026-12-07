import { useEffect, useRef } from "react";

const IST_OFFSET_MS = 5.5 * 3600 * 1000;

/**
 * True during Indian NSE market hours (Mon-Fri, 09:10 - 15:35 IST) so polling
 * cadence can be fast during live sessions and gentle off-hours.
 */
export function isNseMarketHours(now = new Date()): boolean {
  const ist = new Date(now.getTime() + IST_OFFSET_MS);
  const day = ist.getUTCDay();
  if (day === 0 || day === 6) return false;
  const mins = ist.getUTCHours() * 60 + ist.getUTCMinutes();
  return mins >= 9 * 60 + 10 && mins <= 15 * 60 + 35;
}

export interface UseSmartPollingOptions {
  enabled?: boolean;
  pauseWhenHidden?: boolean;
  immediate?: boolean;
}

/**
 * Visibility-aware, overlap-safe polling hook. Pauses while the browser tab
 * is hidden and triggers a fresh catch-up tick when returning to the tab.
 */
export function useSmartPolling(
  fn: () => Promise<void> | void,
  intervalMs: number,
  opts: UseSmartPollingOptions = {},
): void {
  const enabled = opts.enabled ?? true;
  const pauseWhenHidden = opts.pauseWhenHidden ?? true;
  const immediate = opts.immediate ?? false;

  const fnRef = useRef(fn);
  fnRef.current = fn;
  const inFlightRef = useRef(false);

  useEffect(() => {
    if (!enabled || intervalMs <= 0 || typeof window === "undefined") return;

    let cancelled = false;

    const runTick = async () => {
      if (cancelled || inFlightRef.current) return;
      if (pauseWhenHidden && typeof document !== "undefined" && document.visibilityState !== "visible") {
        return;
      }
      inFlightRef.current = true;
      try {
        await fnRef.current();
      } catch {
        // Callers handle/absorb network errors inside fn
      } finally {
        inFlightRef.current = false;
      }
    };

    if (immediate) {
      void runTick();
    }

    const timer = window.setInterval(() => {
      void runTick();
    }, intervalMs);

    const onVisibility = () => {
      if (typeof document !== "undefined" && document.visibilityState === "visible") {
        void runTick();
      }
    };
    if (pauseWhenHidden && typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibility);
    }

    return () => {
      cancelled = true;
      window.clearInterval(timer);
      if (pauseWhenHidden && typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibility);
      }
    };
  }, [enabled, intervalMs, pauseWhenHidden, immediate]);
}

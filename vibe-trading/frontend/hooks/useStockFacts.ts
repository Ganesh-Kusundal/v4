import { useCallback, useEffect, useRef, useState } from "react";
import { isNseMarketHours, useSmartPolling } from "@/hooks/useSmartPolling";
import { api, type StockFacts } from "@/lib/api";

export type FactsState = { rows: StockFacts[]; status: "loading" | "ready" | "failed"; retry(): void };

type Loaded = { key: string; rows: StockFacts[]; status: FactsState["status"] };

const REFRESH_MS = 60_000;

/** Screener rows for named stocks ("NSE:X" or "X"), or the unusual-volume list. */
export function useStockFacts(request: { symbols: string[] } | { unusual: 10 }): FactsState {
  const key = JSON.stringify(request);
  const [loaded, setLoaded] = useState<Loaded>({ key, rows: [], status: "loading" });
  const latest = useRef(key);
  latest.current = key;

  const load = useCallback(async () => {
    const wanted = JSON.parse(key) as { symbols?: string[]; unusual?: number };
    const symbols = wanted.symbols?.map((id) => id.replace(/^NSE:/, ""));
    try {
      const rows =
        symbols?.length === 0
          ? []
          : await api.getStockFacts(symbols ? { symbols } : { order_by: "pace", limit: wanted.unusual });
      if (latest.current === key) setLoaded({ key, rows, status: "ready" });
    } catch {
      // A failed refresh keeps the rows already shown.
      if (latest.current !== key) return;
      setLoaded((old) => (old.key === key && old.status === "ready" ? old : { key, rows: [], status: "failed" }));
    }
  }, [key]);

  useEffect(() => void load(), [load]);
  useSmartPolling(async () => {
    // A failed read is tried again at any hour; the header has no retry of its own.
    if (isNseMarketHours() || (loaded.key === key && loaded.status === "failed")) await load();
  }, REFRESH_MS);

  const retry = () => {
    setLoaded({ key, rows: [], status: "loading" });
    void load();
  };
  // Another stock's rows are never shown while the new ones are on the way.
  return loaded.key === key
    ? { rows: loaded.rows, status: loaded.status, retry }
    : { rows: [], status: "loading", retry };
}

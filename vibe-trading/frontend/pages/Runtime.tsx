import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Loader2, RefreshCw, WifiOff } from "lucide-react";
import { api, type LiveStatus } from "@/lib/api";
import { HaltControl } from "@/components/safety/HaltControl";
import { cn } from "@/lib/utils";

const RUNTIME_POLL_INTERVAL_MS = 15_000;

/**
 * Runtime status from the core health route (`GET /v1/health`): broker
 * availability and feed state as the server reports them, plus the halt
 * control (server safety state only — no local halt flag).
 */
export function Runtime() {
  const [status, setStatus] = useState<LiveStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestSeqRef = useRef(0);
  const activeRequestRef = useRef<{ id: number; controller: AbortController } | null>(null);
  const mountedRef = useRef(false);

  const loadStatus = useCallback(async (mode: "initial" | "refresh" = "refresh") => {
    const requestId = requestSeqRef.current + 1;
    requestSeqRef.current = requestId;
    activeRequestRef.current?.controller.abort();
    const controller = new AbortController();
    activeRequestRef.current = { id: requestId, controller };

    if (mode === "initial") setLoading(true);
    else setRefreshing(true);
    setError(null);
    try {
      const next = await api.getLiveStatus(controller.signal);
      if (!mountedRef.current || activeRequestRef.current?.id !== requestId) return;
      setStatus(next);
    } catch (err) {
      if (controller.signal.aborted) return;
      if (!mountedRef.current || activeRequestRef.current?.id !== requestId) return;
      setStatus(null);
      setError(err instanceof Error ? err.message : "Runtime status unavailable");
    } finally {
      if (mountedRef.current && activeRequestRef.current?.id === requestId) {
        activeRequestRef.current = null;
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    void loadStatus("initial");
    const pollTimer = window.setInterval(() => void loadStatus("refresh"), RUNTIME_POLL_INTERVAL_MS);
    return () => {
      mountedRef.current = false;
      activeRequestRef.current?.controller.abort();
      activeRequestRef.current = null;
      window.clearInterval(pollTimer);
    };
  }, [loadStatus]);

  return (
    <div className="mx-auto max-w-5xl space-y-5 p-4 sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b pb-4">
        <div>
          <h1 className="text-2xl font-semibold">Live / Paper Runtime Status</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Broker availability and feed state from the core health route.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadStatus("refresh")}
          disabled={refreshing}
          className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-50"
        >
          {refreshing ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
          Refresh
        </button>
      </header>

      <HaltControl />

      {error ? (
        <section role="alert" className="rounded-xl border border-danger/30 bg-danger/5 p-5">
          <p className="font-medium text-danger">Runtime status unavailable</p>
          <p className="mt-1 text-sm text-muted-foreground">
            {error}. Treat connector runtime as unavailable until the core health route answers.
          </p>
        </section>
      ) : null}

      {loading && !status ? (
        <div className="flex h-40 items-center justify-center">
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        </div>
      ) : null}

      {status ? (
        <>
          <section className="rounded-xl border bg-card p-5">
            <div className="flex items-center gap-2">
              {status.ready ? (
                <CheckCircle2 className="h-5 w-5 text-success" />
              ) : (
                <WifiOff className="h-5 w-5 text-warning" />
              )}
              <h2 className="font-semibold">
                {status.ready ? "Ready" : "Degraded"} · {status.status}
              </h2>
            </div>
            {status.feed && Object.keys(status.feed).length > 0 ? (
              <p className="mt-2 text-sm text-muted-foreground">
                Feed: {Object.entries(status.feed).map(([k, v]) => `${k}: ${String(v)}`).join(" · ")}
              </p>
            ) : null}
          </section>

          <section className="grid gap-3 sm:grid-cols-2">
            {status.brokers.map((broker) => (
              <article key={broker.name} className="rounded-xl border bg-card p-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="font-mono font-semibold">{broker.name}</h3>
                  <span
                    className={cn(
                      "rounded-full px-2 py-0.5 text-[11px] font-medium",
                      broker.available ? "bg-success/10 text-success" : "bg-danger/10 text-danger",
                    )}
                  >
                    {broker.available ? "available" : "unavailable"}
                  </span>
                </div>
                {broker.error ? <p className="mt-2 text-sm text-danger">{broker.error}</p> : null}
                {broker.health ? (
                  <p className="mt-2 text-xs text-muted-foreground">
                    {Object.entries(broker.health).map(([k, v]) => `${k}: ${String(v)}`).join(" · ")}
                  </p>
                ) : null}
              </article>
            ))}
            {status.brokers.length === 0 ? (
              <p className="text-sm text-muted-foreground">No brokers reported by the core health route.</p>
            ) : null}
          </section>
        </>
      ) : null}
    </div>
  );
}

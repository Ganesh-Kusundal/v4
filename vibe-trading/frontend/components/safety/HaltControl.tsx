import { useCallback, useEffect, useState } from "react";
import { OctagonX, ShieldAlert, ShieldCheck } from "lucide-react";
import { api, type SafetyStatus } from "@/lib/api";
import { cn } from "@/lib/utils";

/**
 * Halt control (W4E T9). Renders only server state from `GET /safety` and
 * sends the two core commands; there is no local halt state — after a
 * command the component re-reads `GET /safety`. Replaces the Node
 * `global_halted` flag the Runtime page used to render.
 */
export function HaltControl() {
  const [safety, setSafety] = useState<SafetyStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const next = await api.getSafety(signal);
      if (!signal?.aborted) {
        setSafety(next);
        setError(null);
      }
    } catch (err) {
      if (!signal?.aborted) {
        setError(err instanceof Error ? err.message : "Safety state unavailable");
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const run = async (command: () => Promise<SafetyStatus>) => {
    setBusy(true);
    setError(null);
    try {
      await command();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Safety command failed");
      await load();
    } finally {
      setBusy(false);
    }
  };

  const tripped = safety?.kill_switch_active === true;
  const armed = safety?.live_orders_armed === true;

  return (
    <section aria-label="Halt control" className="rounded-xl border bg-card p-5 shadow-sm">
      <div className="flex items-center gap-2">
        {tripped ? <OctagonX className="h-5 w-5 text-danger" /> : <ShieldCheck className="h-5 w-5 text-success" />}
        <h2 className="text-base font-semibold">Halt control</h2>
      </div>

      {error ? <p role="alert" className="mt-3 text-sm text-danger">{error}</p> : null}

      <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-3">
        <div>
          <dt className="text-xs text-muted-foreground">Kill switch</dt>
          <dd className={cn("mt-1 font-medium", tripped ? "text-danger" : "text-success")}>
            {safety === null ? "—" : tripped ? "Tripped" : "Clear"}
          </dd>
          {safety?.kill_switch_reason ? (
            <dd className="mt-1 text-xs text-muted-foreground">{safety.kill_switch_reason}</dd>
          ) : null}
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Live orders</dt>
          <dd className="mt-1 font-medium">{safety === null ? "—" : armed ? "Armed" : "Disarmed"}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Orders allowed</dt>
          <dd className="mt-1 font-medium">
            {safety?.orders_allowed === null || safety?.orders_allowed === undefined
              ? "—"
              : safety.orders_allowed
                ? "Yes"
                : "No"}
          </dd>
          {safety?.orders_allowed_reason ? (
            <dd className="mt-1 text-xs text-muted-foreground">{safety.orders_allowed_reason}</dd>
          ) : null}
        </div>
      </dl>

      <div className="mt-4 flex flex-wrap gap-2">
        <button
          type="button"
          disabled={busy || tripped}
          onClick={() => void run(() => api.safetyKillSwitch("trip", "operator halt from UI"))}
          className="inline-flex items-center gap-1.5 rounded-md bg-danger px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
        >
          <ShieldAlert className="h-4 w-4" /> Trip kill switch
        </button>
        <button
          type="button"
          disabled={busy || !tripped}
          onClick={() => void run(() => api.safetyKillSwitch("reset"))}
          className="inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm disabled:opacity-50"
        >
          Reset kill switch
        </button>
        <button
          type="button"
          disabled={busy || armed}
          onClick={() => void run(() => api.safetyLiveOrders("arm"))}
          className="inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm disabled:opacity-50"
        >
          Arm live orders
        </button>
        <button
          type="button"
          disabled={busy || !armed}
          onClick={() => void run(() => api.safetyLiveOrders("disarm"))}
          className="inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm disabled:opacity-50"
        >
          Disarm live orders
        </button>
      </div>
    </section>
  );
}

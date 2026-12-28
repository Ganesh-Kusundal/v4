import { useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { OrderFlowChart, type OrderFlowView } from "@/components/orderflow/OrderFlowChart";
import { useSmartPolling } from "@/hooks/useSmartPolling";
import { api } from "@/lib/api";
import { ApiError } from "@/lib/client";
import { abbreviateNum, formatIstClock } from "@/lib/formatters";
import { cursors, EMPTY_ORDER_FLOW, mergeSnapshot, type OrderFlowData, type OrderFlowSnapshot } from "@/lib/orderflow";
import { cn } from "@/lib/utils";

const INPUT = "h-9 rounded-md border bg-background px-2.5 text-sm";
const CARD = "rounded-xl border bg-card shadow-sm";
const TOGGLES = ["heatmap", "bubbles", "vwap", "profile", "walls", "cvd"] as const;
const DEFAULT_VIEW: OrderFlowView = {
  windowS: 300, intensity: 1, gamma: 0.5, minTrade: 0, largeTrade: 500,
  heatmap: true, bubbles: true, vwap: true, profile: true, walls: true, cvd: true,
};

export function OrderFlow() {
  const { t } = useTranslation();
  const [instrument, setInstrument] = useState("NSE:RELIANCE");
  const [demo, setDemo] = useState(false);
  const [watching, setWatching] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<OrderFlowData>(EMPTY_ORDER_FLOW);
  const [view, setView] = useState(DEFAULT_VIEW);
  const dataRef = useRef(data);
  const watched = useRef<string | null>(null);
  // Bumped by Start, Stop and unmount, so a late reply from an earlier watch is dropped.
  const run = useRef(0);
  const message = (e: unknown) => (e instanceof Error ? e.message : t("orderFlow.requestFailed"));
  const put = (next: OrderFlowData) => { dataRef.current = next; setData(next); };

  const load = async () => {
    const id = watched.current;
    const mine = run.current;
    if (!id) return;
    try {
      const snap = await api.getOrderFlow(id, cursors(dataRef.current));
      if (mine !== run.current) return;
      put(mergeSnapshot(dataRef.current, snap));
      setError(null);
    } catch (e) {
      if (mine !== run.current) return;
      setError(message(e));
      // The server forgot the watch (a restart, or stopped elsewhere).
      if (e instanceof ApiError && e.status === 404) {
        watched.current = null;
        setWatching(false);
      }
    }
  };

  useSmartPolling(load, 1000, { enabled: watching });

  useEffect(() => () => {
    run.current += 1;
    if (watched.current) api.unwatchOrderFlow(watched.current).catch(() => {});
  }, []);

  const start = async (event: FormEvent) => {
    event.preventDefault();
    const id = instrument.trim().toUpperCase();
    const mine = ++run.current;
    setBusy(true);
    setError(null);
    put(EMPTY_ORDER_FLOW);
    try {
      await api.watchOrderFlow({ instrument: id, demo });
      if (mine !== run.current) {
        // The page was left while the watch was starting.
        api.unwatchOrderFlow(id).catch(() => {});
        return;
      }
      watched.current = id;
      await load();
      if (watched.current) setWatching(true);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const stop = async () => {
    const id = watched.current;
    run.current += 1;
    watched.current = null;
    setWatching(false);
    setError(null);
    if (!id) return;
    try {
      await api.unwatchOrderFlow(id);
    } catch (e) {
      setError(message(e));
    }
  };

  const snap = data.latest;
  const isDemo = snap?.demo ?? demo;
  const status = snap && watching ? (snap.demo ? "demo" : snap.status) : null;
  const set = <K extends keyof OrderFlowView>(key: K, value: OrderFlowView[K]) => setView((v) => ({ ...v, [key]: value }));
  const field = (label: string, control: ReactNode) => (
    <label className="flex flex-col gap-1 text-xs font-medium text-muted-foreground">{label}{control}</label>
  );

  return (
    <div className="mx-auto max-w-[100rem] space-y-4 p-4 sm:p-6">
      <header>
        <h1 className="text-2xl font-semibold">{t("orderFlow.title")}</h1>
        <p className="text-sm text-muted-foreground">{t("orderFlow.subtitle")}</p>
      </header>

      <form onSubmit={start} className={cn(CARD, "flex flex-wrap items-end gap-3 p-3")}>
        {field(t("orderFlow.instrument"), <input className={cn(INPUT, "w-64")} required disabled={watching || busy} value={instrument} onChange={(e) => setInstrument(e.target.value)} />)}
        <label className="flex h-9 items-center gap-2 text-sm">
          <input type="checkbox" className="h-4 w-4" disabled={watching || busy} checked={demo} onChange={(e) => setDemo(e.target.checked)} />
          {t("orderFlow.demoData")}
        </label>
        <button type="submit" disabled={watching || busy} className="h-9 rounded-md bg-primary px-5 text-sm font-medium text-primary-foreground disabled:opacity-50">{t("orderFlow.start")}</button>
        <button type="button" disabled={!watching} onClick={stop} className="h-9 rounded-md border border-danger/40 px-4 text-sm font-medium text-danger disabled:opacity-50">{t("orderFlow.stop")}</button>
        {status && (
          <span role="status" aria-label={t("orderFlow.status")} className={cn("rounded-full px-3 py-1 text-xs font-medium", status === "live" ? "bg-success/15 text-success" : status === "waiting" ? "bg-muted text-muted-foreground" : "bg-warning/15 text-warning")}>
            {t(`orderFlow.statuses.${status}`)}
          </span>
        )}
        {watching && snap?.message && <span className="text-sm text-muted-foreground">{snap.message}</span>}
      </form>

      {isDemo && <p className="rounded-lg border border-warning/40 bg-warning/10 px-4 py-2 text-sm font-semibold text-warning">{t("orderFlow.demoLabel")}</p>}
      {error && <div role="alert" className="rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger">{error}</div>}

      <div role="group" aria-label={t("orderFlow.settings")} className={cn(CARD, "flex flex-wrap items-end gap-3 p-3")}>
        {field(t("orderFlow.window"), (
          <select className={INPUT} value={view.windowS} onChange={(e) => set("windowS", Number(e.target.value))}>
            {[5, 10, 30].map((n) => <option key={n} value={n * 60}>{t("orderFlow.minutes", { n })}</option>)}
          </select>
        ))}
        {field(t("orderFlow.intensity"), <input type="range" className="h-9 w-28" min={0.2} max={3} step={0.1} value={view.intensity} onChange={(e) => set("intensity", Number(e.target.value))} />)}
        {field(t("orderFlow.gamma"), <input type="range" className="h-9 w-28" min={0.2} max={2} step={0.1} value={view.gamma} onChange={(e) => set("gamma", Number(e.target.value))} />)}
        {field(t("orderFlow.minTrade"), <input type="number" min={0} className={cn(INPUT, "w-28")} value={view.minTrade} onChange={(e) => set("minTrade", Number(e.target.value))} />)}
        {field(t("orderFlow.largeTrade"), <input type="number" min={1} className={cn(INPUT, "w-28")} value={view.largeTrade} onChange={(e) => set("largeTrade", Number(e.target.value))} />)}
        {TOGGLES.map((key) => (
          <label key={key} className="flex h-9 items-center gap-2 text-sm">
            <input type="checkbox" className="h-4 w-4" checked={view[key]} onChange={(e) => set(key, e.target.checked)} />
            {t(`orderFlow.toggles.${key}`)}
          </label>
        ))}
      </div>

      {!snap
        ? <div className={cn(CARD, "p-10 text-center text-sm text-muted-foreground")}>{t("orderFlow.empty")}</div>
        : (
          <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_22rem]">
            <div className={cn(CARD, "min-w-0 p-3")}><OrderFlowChart data={data} view={view} /></div>
            <SidePanel snap={snap} data={data} largeTrade={view.largeTrade} />
          </div>
        )}
    </div>
  );
}

function SidePanel({ snap, data, largeTrade }: { snap: OrderFlowSnapshot; data: OrderFlowData; largeTrade: number }) {
  const { t } = useTranslation();
  const tape = useMemo(() => data.trades.slice(-80).reverse(), [data.trades]);
  const bids = snap.ladder.bids.slice(0, 10);
  const asks = snap.ladder.asks.slice(0, 10).reverse();
  const max = Math.max(1, ...[...bids, ...asks].map(([, s]) => s));
  const last = data.columns.at(-1);
  const price = (v: number | null | undefined) => (v == null ? "—" : v.toFixed(2));
  const { stats } = snap;
  const tiles = [
    ["tradesPerS", stats.trades_per_s.toFixed(2)],
    ["avgTrade", abbreviateNum(Math.round(stats.avg_trade))],
    ["buy60", abbreviateNum(stats.buy_60s)],
    ["sell60", abbreviateNum(stats.sell_60s)],
    ["delta60", abbreviateNum(stats.delta_60s)],
  ] as const;
  const row = ([p, s]: number[], color: string, bar: string) => (
    <tr key={p} className="font-mono text-xs tabular-nums">
      <td className={cn("px-2 py-0.5", color)}>{p.toFixed(2)}</td>
      <td className="relative px-2 py-0.5 text-right">
        <span aria-hidden="true" className={cn("absolute inset-y-0 right-0", bar)} style={{ width: `${(s / max) * 100}%` }} />
        <span className="relative">{abbreviateNum(s)}</span>
      </td>
    </tr>
  );
  return (
    <div className="space-y-4">
      <section aria-label={t("orderFlow.stats")} className="grid grid-cols-3 gap-2">
        {tiles.map(([key, value]) => (
          <div key={key} className={cn(CARD, "p-2")}>
            <div className="text-[11px] text-muted-foreground">{t(`orderFlow.${key}`)}</div>
            <div className="truncate font-mono text-sm font-semibold tabular-nums">{value}</div>
          </div>
        ))}
      </section>
      <section className={cn(CARD, "p-2")}>
        <h2 className="mb-1 text-sm font-semibold">{t("orderFlow.ladder")}</h2>
        <table aria-label={t("orderFlow.ladder")} className="w-full">
          <tbody>
            {asks.map((level) => row(level, "text-danger", "bg-danger/15"))}
            <tr className="border-y font-mono text-xs text-muted-foreground">
              <td colSpan={2} className="px-2 py-1 text-center">{t("orderFlow.spread", { low: price(last?.best_bid), high: price(last?.best_ask) })}</td>
            </tr>
            {bids.map((level) => row(level, "text-success", "bg-success/15"))}
          </tbody>
        </table>
      </section>
      <section className={cn(CARD, "p-2")}>
        <h2 className="mb-1 text-sm font-semibold">{t("orderFlow.tape")}</h2>
        <div className="max-h-80 overflow-y-auto">
          <table aria-label={t("orderFlow.tape")} className="w-full">
            <thead>
              <tr className="text-left text-[11px] uppercase text-muted-foreground">
                {(["time", "side", "price", "size"] as const).map((key) => <th key={key} className="px-2 font-medium">{t(`orderFlow.${key}`)}</th>)}
              </tr>
            </thead>
            <tbody>
              {tape.map((tr) => (
                <tr key={tr.seq} className={cn("font-mono text-xs tabular-nums", tr.side === "buy" ? "text-success" : "text-danger", tr.size >= largeTrade && "bg-warning/15 font-semibold")}>
                  <td className="px-2">{formatIstClock(tr.t)}</td>
                  <td className="px-2">{t(`orderFlow.sides.${tr.side}`)}</td>
                  <td className="px-2">{tr.price.toFixed(2)}</td>
                  <td className="px-2">{abbreviateNum(tr.size)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

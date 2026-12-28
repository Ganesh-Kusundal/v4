import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { CandlestickChart } from "@/components/charts/CandlestickChart";
import { isNseMarketHours, useSmartPolling } from "@/hooks/useSmartPolling";
import { api, type PriceBar } from "@/lib/api";
import type { Schemas } from "@/lib/client";
import { formatIstTime, formatMetricVal } from "@/lib/formatters";
import { barKey, reduceBars, type BarsState } from "@/lib/reducers";
import { getStreamClient } from "@/lib/stream";
import { cn } from "@/lib/utils";

type Run = Schemas["TickLabRunResponse"];
type Pick = Schemas["TickLabPick"];
type RunBody = Parameters<typeof api.runTickLab>[0];

const istToday = () => new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);

const INPUT = "rounded-md border bg-background px-3 py-2 text-sm";
const money = (v: number) => formatMetricVal("net_profit", v);
const signed = (v: number) => (v > 0 ? "text-success" : v < 0 ? "text-danger" : undefined);

export function TickLab() {
  const { t } = useTranslation();
  const [days, setDays] = useState<string[] | null>(null);
  const [day, setDay] = useState("");
  const [topK, setTopK] = useState("3");
  const [capital, setCapital] = useState("1000000");
  const [slippage, setSlippage] = useState("5");
  const [flip, setFlip] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Run | null>(null);
  // What the result on screen was run with; the live rerun repeats it, not the edited form.
  const [body, setBody] = useState<RunBody | null>(null);
  const [tick, setTick] = useState(0);
  const live = body !== null && body.day === istToday() && isNseMarketHours();

  useSmartPolling(async () => {
    if (!body) return;
    try {
      setResult(await api.runTickLab(body));
      setTick((n) => n + 1);
    } catch {
      // Keep the last result; the next minute tries again.
    }
  }, 60_000, { enabled: live });
  const message = (e: unknown) => (e instanceof Error ? e.message : t("tickLab.requestFailed"));

  useEffect(() => {
    api.getTickLabDays()
      .then((list) => { setDays(list); setDay(list.at(-1) ?? ""); })
      .catch((e) => { setDays([]); setError(message(e)); });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const run = async (event: FormEvent) => {
    event.preventDefault();
    setRunning(true);
    setError(null);
    setResult(null);
    setBody(null);
    const next: RunBody = {
      day, top_k: Number(topK), capital: Number(capital), slippage_bps: Number(slippage), flip, scan_time: "09:45",
    };
    try {
      setResult(await api.runTickLab(next));
      setBody(next);
    } catch (e) {
      setError(message(e));
    } finally {
      setRunning(false);
    }
  };

  const field = (label: string, control: ReactNode) => (
    <label className="flex flex-col gap-1.5 text-sm font-medium">{label}{control}</label>
  );

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
      <h1 className="text-2xl font-semibold">{t("tickLab.title")}</h1>

      <form onSubmit={run} className="flex flex-wrap items-end gap-4 rounded-lg border p-4">
        {field(t("tickLab.day"), (
          <select className={INPUT} value={day} onChange={(e) => setDay(e.target.value)} required>
            {[...(days ?? [])].reverse().map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
        ))}
        {field(t("tickLab.topK"), <input className={INPUT} type="number" min={1} max={15} required value={topK} onChange={(e) => setTopK(e.target.value)} />)}
        {field(t("tickLab.capital"), <input className={INPUT} type="number" min={1} step="any" required value={capital} onChange={(e) => setCapital(e.target.value)} />)}
        {field(t("tickLab.slippage"), <input className={INPUT} type="number" min={0} max={100} step="any" required value={slippage} onChange={(e) => setSlippage(e.target.value)} />)}
        <label className="flex items-center gap-2 py-2 text-sm font-medium">
          <input type="checkbox" className="h-4 w-4" checked={flip} onChange={(e) => setFlip(e.target.checked)} />
          {t("tickLab.flip")}
        </label>
        <button type="submit" disabled={running || !day} className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
          {running ? t("tickLab.running") : t("tickLab.run")}
        </button>
      </form>

      {days === null && <p role="status" className="text-sm text-muted-foreground">{t("tickLab.loadingDays")}</p>}
      {days?.length === 0 && !error && <p className="text-sm text-muted-foreground">{t("tickLab.noDays")}</p>}
      {error && <div role="alert" className="rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger">{error}</div>}

      {result && (
        <>
          {live && <p role="status" className="text-sm font-medium text-success">{t("tickLab.live")}</p>}
          <section aria-label={t("tickLab.summary")} className="rounded-xl border bg-card p-4 shadow-sm">
            <Stats items={[
              [t("tickLab.trades"), result.trades],
              [t("tickLab.fees"), money(result.fees)],
              [t("tickLab.pnl"), money(result.pnl), signed(result.pnl)],
              [t("tickLab.pnlPct"), `${result.pnl_pct.toFixed(3)}%`, signed(result.pnl)],
            ]} />
          </section>
          {result.picks.length === 0 && <p className="text-sm text-muted-foreground">{t("tickLab.noPicks")}</p>}
          {result.picks.map((pick) => <PickCard key={`${result.day}-${pick.symbol}`} day={result.day} pick={pick} live={live} tick={tick} />)}
        </>
      )}
    </div>
  );
}

function Stats({ items }: { items: [string, ReactNode, string?][] }) {
  return (
    <dl className="flex flex-wrap gap-x-8 gap-y-2">
      {items.map(([label, value, className]) => (
        <div key={label}>
          <dt className="text-xs text-muted-foreground">{label}</dt>
          <dd className={cn("font-mono tabular-nums", className)}>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function PickCard({ day, pick, live, tick }: { day: string; pick: Pick; live: boolean; tick: number }) {
  const { t } = useTranslation();
  return (
    <section aria-label={pick.symbol} className="space-y-3 rounded-xl border bg-card p-4 shadow-sm">
      <h2 className="text-lg font-semibold">{pick.symbol}</h2>
      <Stats items={[
        [t("tickLab.rank"), pick.rank],
        [t("tickLab.score"), pick.score.toFixed(2)],
        [t("tickLab.preRet"), pick.pre_ret_pct.toFixed(2)],
        [t("tickLab.orWidth"), pick.or_width_pct.toFixed(2)],
        [t("tickLab.gap"), pick.gap_pct.toFixed(2)],
        [t("tickLab.scanPrice"), pick.scan_price.toFixed(2)],
        [t("tickLab.pnl"), money(pick.pnl), signed(pick.pnl)],
      ]} />
      <PickChart day={day} pick={pick} live={live} tick={tick} />
      {pick.fills.length === 0
        ? <p className="text-sm text-muted-foreground">{t("tickLab.noFills")}</p>
        : <Table
            label={t("tickLab.fills", { symbol: pick.symbol })}
            head={[t("tickLab.time"), t("tickLab.side"), t("tickLab.price"), t("tickLab.qty"), t("tickLab.fee"), t("tickLab.reason")]}
            rows={pick.fills.map((f) => [formatIstTime(f.time), f.side, f.price.toFixed(2), f.qty, money(f.fee), f.reason ?? "—"])}
          />}
      {pick.rejected.length > 0 && (
        <>
          <h3 className="text-sm font-medium text-warning">{t("tickLab.rejected", { symbol: pick.symbol })}</h3>
          <Table
            label={t("tickLab.rejected", { symbol: pick.symbol })}
            head={[t("tickLab.time"), t("tickLab.side"), t("tickLab.qty"), t("tickLab.reason")]}
            rows={pick.rejected.map((r) => [formatIstTime(r.time), r.side, r.qty, r.reason ?? "—"])}
          />
        </>
      )}
    </section>
  );
}

function Table({ label, head, rows }: { label: string; head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="overflow-x-auto">
      <table aria-label={label} className="w-full whitespace-nowrap text-sm">
        <thead>
          <tr className="border-b text-left text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
            {head.map((h) => <th key={h} className="py-2 pr-4">{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} className="border-b last:border-0">
              {row.map((cell, j) => <td key={j} className="py-2 pr-4 font-mono text-xs tabular-nums">{cell}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The pick's 1m session with its fills marked. */
function PickChart({ day, pick, live, tick }: { day: string; pick: Pick; live: boolean; tick: number }) {
  const { t } = useTranslation();
  const [bars, setBars] = useState<PriceBar[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    const from = Date.parse(`${day}T00:00:00+05:30`) / 1000;
    api.getChartHistory(pick.instrument, { interval: "1m", from, to: from + 86399 }, ctrl.signal)
      .then((res) => setBars(res.bars.map((b) => ({ ...b, time: String(b.time) }))))
      .catch((e) => { if (!ctrl.signal.aborted) setError(e instanceof Error ? e.message : String(e)); });
    return () => ctrl.abort();
  }, [day, pick.instrument, tick]); // each live rerun also reloads the completed bars

  // The forming 1m bar, straight from the stream, as the other live charts do.
  const [forming, setForming] = useState<BarsState>({});
  useEffect(() => {
    if (!live) return;
    const client = getStreamClient();
    const sub = [{ instrument: pick.instrument, interval: "1m" }];
    const off = client.on((envelope) => setForming((prev) => reduceBars(prev, envelope)));
    client.subscribeBars(sub);
    return () => { off(); client.unsubscribeBars(sub); };
  }, [live, pick.instrument]);

  const shown = useMemo(() => {
    const bar = live ? forming[barKey(pick.instrument, "1m")] : undefined;
    if (!bars || !bar) return bars;
    const last = bars.at(-1);
    if (last && Number(last.time) > Number(bar.time)) return bars; // history is already past it
    const next: PriceBar = { time: String(bar.time), open: bar.open, high: bar.high, low: bar.low, close: bar.close, volume: bar.volume };
    return last && Number(last.time) === Number(bar.time) ? [...bars.slice(0, -1), next] : [...bars, next];
  }, [bars, forming, live, pick.instrument]);

  if (error) return <p role="alert" className="text-sm text-danger">{t("tickLab.chartFailed", { message: error })}</p>;
  if (!shown) return <p className="text-sm text-muted-foreground">{t("tickLab.chartLoading")}</p>;
  if (shown.length === 0) return <p className="text-sm text-muted-foreground">{t("tickLab.noBars")}</p>;
  return (
    <CandlestickChart
      data={shown}
      markers={pick.fills.map((f) => ({ time: String(f.time), side: f.side, price: f.price }))}
      height={360}
      hideRangeSelector
      serverIndicatorsOnly
    />
  );
}

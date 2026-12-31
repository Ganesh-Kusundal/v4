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
type Paper = Schemas["TickLabPaperState"];
const ACTIVE: Paper["status"][] = ["waiting_for_scan", "waiting_for_bars", "running"];
type RunBody = Parameters<typeof api.runTickLab>[0];

const istToday = () => new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);

const INPUT = "h-9 rounded-md border bg-background px-2.5 text-sm";
const CARD = "rounded-xl border bg-card shadow-sm";
const TH = "px-3 py-2 text-left text-[11px] font-medium uppercase tracking-wide text-muted-foreground";
const TD = "px-3 py-2 font-mono text-xs tabular-nums";
const money = (v: number) => formatMetricVal("net_profit", v);
const signed = (v: number) => (v > 0 ? "text-success" : v < 0 ? "text-danger" : undefined);
/** IST clock of a fill; a per tick fill inside a minute keeps its seconds. */
const fillClock = (time: number) => formatIstTime(time - (time % 60)).slice(-5) + (time % 60 ? `:${String(time % 60).padStart(2, "0")}` : "");
/** The last point at or before *now*; a pick with no bar in a minute keeps its last one. */
const pointAt = <P extends { time: number }>(points: P[], now: number) => points.filter((p) => p.time <= now).at(-1);
const DASH = "—";
const pct = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;

/** `only` makes it the Momentum page: its two strategies, their rules, and a scan all morning. */
export function TickLab({ only }: { only?: "momentum" } = {}) {
  const { t } = useTranslation();
  const [days, setDays] = useState<string[] | null>(null);
  const [day, setDay] = useState("");
  const [topK, setTopK] = useState("3");
  const [capital, setCapital] = useState("1000000");
  const [slippage, setSlippage] = useState("5");
  const [flip, setFlip] = useState(false);
  const [strategy, setStrategy] = useState<NonNullable<RunBody["strategy"]>>(only ? "mtf_zone" : "halftrend");
  const [stop, setStop] = useState("");
  const [target, setTarget] = useState("");
  const [tickExits, setTickExits] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Run | null>(null);
  // The paper session: today's picks on live quotes. "paper" shows it in place of the stored run.
  const [paper, setPaper] = useState<Paper | null>(null);
  const [view, setView] = useState<"run" | "paper">("run");
  const paperActive = paper !== null && ACTIVE.includes(paper.status);
  const shown = view === "paper" ? paper?.run ?? null : result;
  const [selected, setSelected] = useState<string | null>(null);
  // What the result on screen was run with; the live rerun repeats it, not the edited form.
  const [body, setBody] = useState<RunBody | null>(null);
  const [tick, setTick] = useState(0);
  // Replay: an index into the run's minutes. null is the end of the run.
  const [cursor, setCursor] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(5);
  const minutes = shown?.timeline ?? [];
  const last = minutes.length - 1;
  const replaying = cursor !== null && cursor < last;
  // The start of the minute on screen. A cut-off run equals the full run up to it (a server test proves it).
  const now = replaying ? minutes[cursor].time : null;

  useEffect(() => {
    if (!playing) return;
    const id = window.setInterval(() => setCursor((c) => Math.min((c ?? 0) + speed, last)), 1000);
    return () => window.clearInterval(id);
  }, [playing, speed, last]);
  useEffect(() => {
    if (playing && cursor !== null && cursor >= last) setPlaying(false);
  }, [playing, cursor, last]);
  const live = body !== null && body.day === istToday() && isNseMarketHours();
  const message = (e: unknown) => (e instanceof Error ? e.message : t("tickLab.requestFailed"));

  useSmartPolling(async () => {
    if (!body) return;
    try {
      setResult(await api.runTickLab(body));
      setTick((n) => n + 1);
    } catch {
      // Keep the last result; the next minute tries again.
    }
  }, 60_000, { enabled: live && view === "run" });

  useSmartPolling(async () => {
    try { setPaper(await api.getTickLabPaper()); } catch { /* the next poll tries again */ }
  }, 5_000, { enabled: paperActive });
  const chartsLive = view === "paper" ? paperActive : live;
  // A new minute in the paper run reloads the chart's finished bars.
  const chartTick = view === "paper" ? minutes.length : tick;

  useEffect(() => {
    api.getTickLabPaper()
      .then((state) => { setPaper(state); if (ACTIVE.includes(state.status)) setView("paper"); })
      .catch(() => { /* no paper session to show */ });
    api.getTickLabDays()
      .then((list) => { setDays(list); setDay(list.at(-1) ?? ""); })
      .catch((e) => { setDays([]); setError(message(e)); });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Every strategy but HalfTrend sets its own stop and target, checked on every tick; the form's levels are HalfTrend's.
  const sweep = strategy !== "halftrend";
  // Whose rules the Momentum page states.
  const rules = strategy === "momentum_flag" ? "momentum_flag" : "mtf_zone";
  const levels = () => (sweep
    ? { strategy, tick_exits: true }
    : stop && target ? { stop_pct: Number(stop), target_pct: Number(target), tick_exits: tickExits } : {});
  const paperCall = async (call: () => Promise<Paper>) => {
    setError(null);
    setCursor(null);
    setPlaying(false);
    try {
      setPaper(await call());
      setView("paper");
    } catch (e) {
      setError(message(e));
    }
  };
  const startPaper = () => paperCall(() => api.startTickLabPaper({
    top_k: Number(topK), capital: Number(capital), slippage_bps: Number(slippage), flip, ...levels(),
  }));

  const run = async (event: FormEvent) => {
    event.preventDefault();
    setView("run");
    setRunning(true);
    setError(null);
    setResult(null);
    setBody(null);
    setCursor(null);
    setPlaying(false);
    const next: RunBody = {
      day, top_k: Number(topK), capital: Number(capital), slippage_bps: Number(slippage), flip, scan_time: "09:45",
      // The momentum page scans all morning, as its paper session does.
      rolling: Boolean(only),
      // The server takes the two levels as a pair; the form requires both or neither.
      ...levels(),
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
    <label className="flex flex-col gap-1 text-xs font-medium text-muted-foreground">{label}{control}</label>
  );
  const pick = shown?.picks.find((p) => p.symbol === selected) ?? shown?.picks[0];

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">{t(only ? "momentum.title" : "tickLab.title")}</h1>
          <p className="text-sm text-muted-foreground">{t(only ? "momentum.subtitle" : "tickLab.subtitle")}</p>
        </div>
        {(view === "paper" ? paperActive : live) && (
          <span role="status" className="inline-flex items-center gap-2 rounded-full border border-success/40 bg-success/10 px-3 py-1 text-xs font-medium text-success">
            <span className="h-2 w-2 animate-pulse rounded-full bg-success" aria-hidden="true" />
            {view === "paper" ? t("tickLab.paperLive") : t("tickLab.live")}
          </span>
        )}
      </header>

      {only && (
        <section aria-label={t("momentum.rules")} className={cn(CARD, "p-4")}>
          <h2 className="text-sm font-semibold">{t("momentum.rules")}</h2>
          <p className="mt-2 rounded-md border border-warning/40 bg-warning/10 p-2 text-sm font-medium text-warning">{t(`momentum.${rules}.backtest`)}</p>
          <dl className="mt-2 grid gap-x-4 gap-y-1.5 text-sm sm:grid-cols-[7rem_1fr]">
            {(["stocks", "entry", "exit", "size", "notDone"] as const).map((rule) => (
              <div key={rule} className="contents">
                <dt className="font-medium text-muted-foreground">{t(`momentum.${rule}Label`)}</dt>
                <dd>{t(rule === "entry" || rule === "exit" ? `momentum.${rules}.${rule}` : `momentum.${rule}`)}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}

      <form onSubmit={run} className={cn(CARD, "flex flex-wrap items-end gap-3 p-3")}>
        {field(t("tickLab.day"), (
          <select className={INPUT} value={day} onChange={(e) => setDay(e.target.value)} required>
            {[...(days ?? [])].reverse().map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
        ))}
        {only && field(t("momentum.choice"), (
          <select className={INPUT} value={strategy} onChange={(e) => setStrategy(e.target.value as typeof strategy)}>
            <option value="mtf_zone">{t("momentum.mtf_zone.name")}</option>
            <option value="momentum_flag">{t("momentum.momentum_flag.name")}</option>
          </select>
        ))}
        {!only && field(t("tickLab.strategy"), (
          <select className={INPUT} value={strategy} onChange={(e) => setStrategy(e.target.value as typeof strategy)}>
            <option value="halftrend">{t("tickLab.strategyHalftrend")}</option>
            <option value="sweep_poc">{t("tickLab.strategySweepPoc")}</option>
          </select>
        ))}
        {field(t("tickLab.topK"), <input className={cn(INPUT, "w-24")} type="number" min={1} max={15} required value={topK} onChange={(e) => setTopK(e.target.value)} />)}
        {field(t("tickLab.capital"), <input className={cn(INPUT, "w-36")} type="number" min={1} step="any" required value={capital} onChange={(e) => setCapital(e.target.value)} />)}
        {field(t("tickLab.slippage"), <input className={cn(INPUT, "w-24")} type="number" min={0} max={100} step="any" required value={slippage} onChange={(e) => setSlippage(e.target.value)} />)}
        {!only && field(t("tickLab.stop"), <input className={cn(INPUT, "w-24")} type="number" min={0.1} max={20} step="any" placeholder={t("tickLab.off")} disabled={sweep} required={!sweep && Boolean(target)} value={stop} onChange={(e) => setStop(e.target.value)} />)}
        {!only && field(t("tickLab.target"), <input className={cn(INPUT, "w-24")} type="number" min={0.1} max={50} step="any" placeholder={t("tickLab.off")} disabled={sweep} required={!sweep && Boolean(stop)} value={target} onChange={(e) => setTarget(e.target.value)} />)}
        {!only && (
          <>
            <label className="flex h-9 items-center gap-2 text-sm">
              <input type="checkbox" className="h-4 w-4" disabled={sweep || !stop || !target} checked={sweep || tickExits} onChange={(e) => setTickExits(e.target.checked)} />
              {t("tickLab.tickExits")}
            </label>
            <label className="flex h-9 items-center gap-2 text-sm">
              <input type="checkbox" className="h-4 w-4" disabled={sweep} checked={flip} onChange={(e) => setFlip(e.target.checked)} />
              {t("tickLab.flip")}
            </label>
          </>
        )}
        <button type="submit" disabled={running || !day} className="ml-auto h-9 rounded-md bg-primary px-5 text-sm font-medium text-primary-foreground disabled:opacity-50">
          {running ? t("tickLab.running") : t(only ? "momentum.run" : "tickLab.run")}
        </button>
        {paperActive
          ? <button type="button" onClick={() => paperCall(api.stopTickLabPaper)} className="h-9 rounded-md border border-danger/40 px-4 text-sm font-medium text-danger">{t("tickLab.paperStop")}</button>
          : <button type="button" onClick={startPaper} className="h-9 rounded-md border px-4 text-sm font-medium">{t(only ? "momentum.paperStart" : "tickLab.paperStart")}</button>}
      </form>

      {paper && paper.status !== "idle" && (
        <div role="status" aria-label={t("tickLab.paper")} className={cn(CARD, "flex flex-wrap items-center gap-3 p-3 text-sm")}>
          <span className="font-semibold">{t("tickLab.paper")}</span>
          <span className={cn("rounded px-2 py-0.5 text-xs font-medium", paper.status === "error" ? "bg-danger/15 text-danger" : paperActive ? "bg-success/15 text-success" : "bg-muted text-muted-foreground")}>
            {paper.status.replaceAll("_", " ")}
          </span>
          {/* Missed bars or a quiet feed make the paper result unreliable: the server says so in the message. */}
          <span className={paper.health && (paper.health.stale || paper.health.missed_minutes > 0 || paper.health.dropped_quotes > 0) ? "font-medium text-warning" : "text-muted-foreground"}>{paper.message}</span>
          {only && paper.params && (paper.params.strategy ?? "halftrend") !== strategy && (
            <span className="font-medium text-warning">{t("momentum.otherStrategy", { strategy: paper.params.strategy ?? "halftrend" })}</span>
          )}
          {view === "run" && <button type="button" className="ml-auto underline" onClick={() => setView("paper")}>{t("tickLab.paperShow")}</button>}
        </div>
      )}

      {days === null && <p role="status" className="text-sm text-muted-foreground">{t("tickLab.loadingDays")}</p>}
      {days?.length === 0 && !error && <p className="text-sm text-muted-foreground">{t("tickLab.noDays")}</p>}
      {error && <div role="alert" className="rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger">{error}</div>}
      {!shown && view === "run" && !error && !running && days !== null && days.length > 0 && (
        <div className={cn(CARD, "p-10 text-center text-sm text-muted-foreground")}>{t(only ? "momentum.empty" : "tickLab.empty")}</div>
      )}

      {shown && (
        <>
          <section aria-label={t("tickLab.summary")} className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {replaying
              ? <Tile label={t("tickLab.pnlAt", { time: fillClock(minutes[cursor].time) })} value={money(minutes[cursor].pnl)} className={signed(minutes[cursor].pnl)} />
              : <Tile label={t("tickLab.pnl")} value={money(shown.pnl)} className={signed(shown.pnl)} />}
            <Tile label={t("tickLab.pnlPct")} value={replaying ? DASH : `${shown.pnl_pct.toFixed(3)}%`} className={replaying ? undefined : signed(shown.pnl)} />
            <Tile label={t("tickLab.trades")} value={replaying ? DASH : shown.trades} />
            <Tile label={t("tickLab.fees")} value={replaying ? DASH : money(shown.fees)} />
            <Tile label={t("tickLab.capitalPerStock")} value={money(shown.capital_per_stock)} />
            <Tile label={t("tickLab.candidates")} value={shown.candidates} />
          </section>

          {last > 0 && (
            <div role="group" aria-label={t("tickLab.replay")} className={cn(CARD, "flex flex-wrap items-center gap-3 p-3")}>
              <button
                type="button"
                className="h-9 w-20 rounded-md bg-primary text-sm font-medium text-primary-foreground"
                onClick={() => { if (!playing && !replaying) setCursor(0); setPlaying(!playing); }}
              >
                {playing ? t("tickLab.pause") : t("tickLab.play")}
              </button>
              <button type="button" className={cn(INPUT, "px-3")} aria-label={t("tickLab.stepBack")} onClick={() => { setPlaying(false); setCursor(Math.max((cursor ?? last) - 1, 0)); }}>‹</button>
              <button type="button" className={cn(INPUT, "px-3")} aria-label={t("tickLab.stepForward")} onClick={() => { setPlaying(false); setCursor(Math.min((cursor ?? last) + 1, last)); }}>›</button>
              <input
                type="range" className="min-w-40 flex-1" aria-label={t("tickLab.seek")}
                min={0} max={last} value={cursor ?? last}
                onChange={(e) => setCursor(Number(e.target.value))}
              />
              <span className="w-12 font-mono text-sm tabular-nums">{fillClock(minutes[cursor ?? last].time)}</span>
              <label className="flex items-center gap-2 text-xs text-muted-foreground">
                {t("tickLab.speed")}
                <select className={INPUT} value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>
                  {[1, 5, 15, 30].map((n) => <option key={n} value={n}>{t("tickLab.minPerSec", { n })}</option>)}
                </select>
              </label>
              <button type="button" className={cn(INPUT, "px-3")} disabled={!replaying} onClick={() => { setPlaying(false); setCursor(null); }}>{t("tickLab.toEnd")}</button>
            </div>
          )}

          {shown.picks.length === 0
            ? <p className="text-sm text-muted-foreground">{t("tickLab.noPicks")}</p>
            : (
              <div className={cn(CARD, "overflow-x-auto")}>
                <table aria-label={t("tickLab.picks")} className="w-full whitespace-nowrap">
                  <thead>
                    <tr className="border-b">
                      {[t("tickLab.rank"), t("tickLab.symbol"), t("tickLab.score"), t("tickLab.preRet"), t("tickLab.orWidth"), t("tickLab.gap"), t("tickLab.scanPrice"), ...(only ? [t("momentum.pickedAt"), t("momentum.floatTraded"), t("momentum.news")] : []), t("tickLab.trades"), t("tickLab.pnl")]
                        .map((h) => <th key={h} className={TH}>{h}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {shown.picks.map((p) => (
                      <tr
                        key={p.symbol}
                        onClick={() => setSelected(p.symbol)}
                        className={cn("cursor-pointer border-b last:border-0 hover:bg-muted/40", p === pick && "bg-primary/10")}
                      >
                        <td className={TD}>{p.rank}</td>
                        <td className={TD}>
                          <button type="button" aria-pressed={p === pick} onClick={() => setSelected(p.symbol)} className="font-sans text-sm font-semibold">
                            {p.symbol}
                          </button>
                        </td>
                        <td className={TD}>{p.score.toFixed(2)}</td>
                        <td className={cn(TD, signed(p.pre_ret_pct))}>{pct(p.pre_ret_pct)}</td>
                        <td className={TD}>{p.or_width_pct.toFixed(2)}%</td>
                        <td className={cn(TD, signed(p.gap_pct))}>{pct(p.gap_pct)}</td>
                        <td className={TD}>{p.scan_price.toFixed(2)}</td>
                        {only && <td className={TD}>{p.picked_at ?? DASH}</td>}
                        {only && <td className={TD}>{p.float_traded_pct == null ? DASH : `${p.float_traded_pct.toFixed(2)}%`}</td>}
                        {only && <td className="max-w-xs truncate px-3 py-2 text-xs" title={p.news ?? undefined}>{p.news ?? DASH}</td>}
                        <td className={TD}>{now === null ? p.trades : DASH}</td>
                        <PnlCell pick={p} now={now} />
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

          {pick && <PickDetail key={`${shown.day}-${pick.symbol}`} day={shown.day} pick={pick} live={chartsLive} tick={chartTick} now={now} />}
        </>
      )}
    </div>
  );
}

function Tile({ label, value, className }: { label: string; value: ReactNode; className?: string }) {
  return (
    <div className={cn(CARD, "p-3")}>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className={cn("mt-1 truncate font-mono text-base font-semibold tabular-nums", className)}>{value}</div>
    </div>
  );
}

/** A pick's P&L: the run's, or the server's figure for the minute on screen during a replay. */
function PnlCell({ pick, now }: { pick: Pick; now: number | null }) {
  const pnl = now === null ? pick.pnl : pointAt(pick.timeline, now)?.pnl;
  return <td className={cn(TD, "font-semibold", pnl === undefined ? undefined : signed(pnl))}>{pnl === undefined ? DASH : money(pnl)}</td>;
}

/** The selected pick: its chart beside its fills. During a replay, only what had happened by *now*. */
function PickDetail({ day, pick, live, tick, now }: { day: string; pick: Pick; live: boolean; tick: number; now: number | null }) {
  const { t } = useTranslation();
  const point = now === null ? pick.timeline.at(-1) : pointAt(pick.timeline, now);
  const pnl = now === null ? pick.pnl : point?.pnl;
  // A per tick fill carries seconds, so it belongs to the minute it falls in.
  const fills = now === null ? pick.fills : pick.fills.filter((f) => f.time < now + 60);
  return (
    <section aria-label={pick.symbol} className="grid gap-4 lg:grid-cols-3">
      <div className={cn(CARD, "p-3 lg:col-span-2")}>
        <div className="mb-2 flex items-baseline justify-between gap-3">
          <h2 className="text-lg font-semibold">{pick.symbol}</h2>
          <span className="flex items-baseline gap-4 font-mono text-sm tabular-nums">
            {point !== undefined && point.position !== 0 && <span className="text-muted-foreground">{t("tickLab.position", { qty: point.position })}</span>}
            {pnl !== undefined && <span className={cn("font-semibold", signed(pnl))}>{money(pnl)}</span>}
          </span>
        </div>
        <PickChart day={day} pick={pick} fills={fills} live={live} tick={tick} now={now} />
      </div>
      <div className={cn(CARD, "space-y-3 p-3")}>
        <h3 className="text-sm font-semibold">{t("tickLab.fills", { symbol: pick.symbol })}</h3>
        {fills.length === 0
          ? <p className="text-sm text-muted-foreground">{t("tickLab.noFills")}</p>
          : <Table
              label={t("tickLab.fills", { symbol: pick.symbol })}
              head={[t("tickLab.time"), t("tickLab.side"), t("tickLab.price"), t("tickLab.qty"), t("tickLab.fee"), t("tickLab.reason")]}
              rows={fills.map((f) => [fillClock(f.time), <Side key="s" side={f.side} />, f.price.toFixed(2), f.qty, money(f.fee), (f.reason ?? "—").replace("_", " ")])}
            />}
        {pick.rejected.length > 0 && (
          <>
            <h3 className="text-sm font-semibold text-warning">{t("tickLab.rejected", { symbol: pick.symbol })}</h3>
            <Table
              label={t("tickLab.rejected", { symbol: pick.symbol })}
              head={[t("tickLab.time"), t("tickLab.side"), t("tickLab.qty"), t("tickLab.reason")]}
              rows={pick.rejected.map((r) => [formatIstTime(r.time).slice(-5), <Side key="s" side={r.side} />, r.qty, r.reason ?? "—"])}
            />
          </>
        )}
      </div>
    </section>
  );
}

function Side({ side }: { side: string }) {
  return (
    <span className={cn("rounded px-1.5 py-0.5 text-[10px] font-semibold", side === "BUY" ? "bg-success/15 text-success" : "bg-danger/15 text-danger")}>
      {side}
    </span>
  );
}

function Table({ label, head, rows }: { label: string; head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="overflow-x-auto">
      <table aria-label={label} className="w-full whitespace-nowrap">
        <thead>
          <tr className="border-b">{head.map((h) => <th key={h} className={cn(TH, "px-2")}>{h}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} className="border-b last:border-0">
              {row.map((cell, j) => <td key={j} className={cn(TD, "px-2")}>{cell}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The pick's 1m session with its fills marked. */
function PickChart({ day, pick, fills, live, tick, now }: { day: string; pick: Pick; fills: Pick["fills"]; live: boolean; tick: number; now: number | null }) {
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
    if (bars && now !== null) return bars.filter((b) => Number(b.time) <= now);
    const bar = live ? forming[barKey(pick.instrument, "1m")] : undefined;
    if (!bars || !bar) return bars;
    const last = bars.at(-1);
    if (last && Number(last.time) > Number(bar.time)) return bars; // history is already past it
    const next: PriceBar = { time: String(bar.time), open: bar.open, high: bar.high, low: bar.low, close: bar.close, volume: bar.volume };
    return last && Number(last.time) === Number(bar.time) ? [...bars.slice(0, -1), next] : [...bars, next];
  }, [bars, forming, live, now, pick.instrument]);

  if (error) return <p role="alert" className="text-sm text-danger">{t("tickLab.chartFailed", { message: error })}</p>;
  if (!shown) return <p className="text-sm text-muted-foreground">{t("tickLab.chartLoading")}</p>;
  if (shown.length === 0) return <p className="text-sm text-muted-foreground">{t("tickLab.noBars")}</p>;
  return (
    <CandlestickChart
      data={shown}
      markers={fills.map((f) => ({ time: String(f.time - (f.time % 60)), side: f.side, price: Number(f.price.toFixed(2)) }))}
      height={440}
      hideRangeSelector
      serverIndicatorsOnly
    />
  );
}

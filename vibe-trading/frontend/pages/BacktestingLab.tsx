import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle } from "lucide-react";
import {
  api,
  type BacktestStrategy,
  type EquityPoint,
  type IndicatorCatalogueEntry,
  type IndicatorPoint,
  type PriceBar,
  type RunData,
} from "@/lib/api";
import { getStreamClient } from "@/lib/stream";
import { planFor, STYLE_PRESETS, tradingDaysOf, type LabStyle } from "@/lib/backtestStyles";
import { formatIstTime, LAB_METRIC_GROUPS } from "@/lib/formatters";
import { SetupBar, type SetupValues } from "@/components/backtest/SetupBar";
import { MetricsCard } from "@/components/chat/MetricsCard";
import { CandlestickChart, type TradeLevel } from "@/components/charts/CandlestickChart";
import { EquityChart } from "@/components/charts/EquityChart";
import { RiskDrawdownPanel } from "@/components/charts/RiskDrawdownPanel";
import { TradesTab } from "@/components/run/TradesTab";
import { cn } from "@/lib/utils";

/** What every lab tab renders from. A Replay tab is one more entry in `tabs` below and gets the same. */
export interface LabTabProps {
  run: RunData;
  /** The run window's bars from the market-history client, chart-ready (time = UTC epoch seconds as a string). */
  bars: PriceBar[];
  /** Server indicator series keyed `${id}.${plot}`, for the indicators the user picked. */
  indicatorSeries: Record<string, IndicatorPoint[]>;
  /** IST trading day ("YYYY-MM-DD") picked from the Trades tab, or null. */
  selectedDay: string | null;
  onSelectDay: (day: string) => void;
}

interface LabTab {
  id: string;
  label: string;
  render: (props: LabTabProps) => ReactNode;
}

type PlanBody = ReturnType<typeof planFor>;

const errorText = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);

/** The style's default window as IST dates, taken from planFor so the page holds no window rule. */
function windowDates(style: LabStyle): Pick<SetupValues, "fromDate" | "toDate"> {
  const body = planFor(style, { strategyId: "", universe: [] });
  return { fromDate: tradingDaysOf([body.from as number])[0], toDate: tradingDaysOf([body.to as number])[0] };
}

/** An IST date input as UTC epoch seconds: the start of that day, or its last second. */
function istEpoch(day: string, endOfDay: boolean): number | undefined {
  const ms = Date.parse(`${day}T${endOfDay ? "23:59:59" : "00:00:00"}+05:30`);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : undefined;
}

function defaultsOf(strategies: BacktestStrategy[] | null, id: string): Record<string, string> {
  const strategy = strategies?.find((s) => s.id === id);
  return Object.fromEntries((strategy?.params ?? []).map((p) => [p.name, String(p.default)]));
}

/**
 * Stop/target lines for each entry fill. Fills are matched to round trips on (time, side): a trip's
 * entry fill gets a line ending at its exit; its exit fill (which repeats the bracket) draws none;
 * a fill no trip accounts for opened the position still held at the end, so its line runs on.
 */
function entryLevels(run: RunData | null): TradeLevel[] {
  const entries = new Map<string, number[]>(); // "time|side" -> exit times, one per trip
  const exits = new Map<string, number>(); // "time|side" -> count
  for (const trip of run?.round_trips ?? []) {
    const [open, close] = trip.side === "LONG" ? ["BUY", "SELL"] : ["SELL", "BUY"];
    const key = `${trip.entry_time}|${open}`;
    entries.set(key, [...(entries.get(key) ?? []), trip.exit_time]);
    exits.set(`${trip.exit_time}|${close}`, (exits.get(`${trip.exit_time}|${close}`) ?? 0) + 1);
  }
  const out: TradeLevel[] = [];
  for (const m of run?.trade_markers ?? []) {
    if (m.rejected) continue;
    const key = `${Number(m.time)}|${m.side}`;
    const exitCount = exits.get(key) ?? 0;
    if (exitCount > 0) {
      exits.set(key, exitCount - 1);
      continue;
    }
    const until = entries.get(key)?.shift();
    if (m.stop == null && m.target == null) continue;
    out.push({ time: Number(m.time), stop: m.stop, target: m.target, ...(until != null ? { until } : {}) });
  }
  return out;
}

/** Equity points labelled on the IST wall clock for the chart axis; values untouched. */
const istAxis = (curve?: EquityPoint[]) => curve?.map((p) => ({ ...p, time: formatIstTime(Number(p.time)) }));

/**
 * Backtesting lab: a research run (202 + run id, polled back) with every number from the server.
 * Setup -> planFor body; results as grouped metric cards and Chart / Equity / Trades tabs.
 */
export function BacktestingLab() {
  const { t } = useTranslation();
  const [values, setValues] = useState<SetupValues>(() => ({
    symbol: "RELIANCE",
    style: "intraday",
    interval: STYLE_PRESETS.intraday.interval,
    strategyId: "",
    params: {},
    capital: "100000",
    ...windowDates("intraday"),
  }));
  const [strategies, setStrategies] = useState<BacktestStrategy[] | null>(null);
  const [strategiesError, setStrategiesError] = useState<string | null>(null);
  const [catalogue, setCatalogue] = useState<IndicatorCatalogueEntry[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [submitted, setSubmitted] = useState<{ body: PlanBody; symbol: string } | null>(null);
  const [run, setRun] = useState<RunData | null>(null);
  const [bars, setBars] = useState<PriceBar[]>([]);
  const [indicatorSeries, setIndicatorSeries] = useState<Record<string, IndicatorPoint[]>>({});
  const [selectedDay, setSelectedDay] = useState<string | null>(null);
  const [tab, setTab] = useState("chart");
  const [error, setError] = useState<string | null>(null);
  const [chartError, setChartError] = useState<string | null>(null);
  const [indicatorError, setIndicatorError] = useState<string | null>(null);
  const [capitalError, setCapitalError] = useState<string | null>(null);
  const [replayStatus, setReplayStatus] = useState<string>("idle");
  // The one run (or pending submission) this page follows; any other response is stale and ignored.
  const activeRun = useRef<string | null>(null);
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const stopPolling = useCallback(() => {
    activeRun.current = null;
    if (pollTimer.current) clearTimeout(pollTimer.current);
    pollTimer.current = null;
  }, []);

  useEffect(() => stopPolling, [stopPolling]);

  useEffect(() => {
    let live = true;
    api.getBacktestStrategies()
      .then((list) => {
        if (!live) return;
        setStrategies(list);
        setValues((v) => (v.strategyId ? v : { ...v, strategyId: list[0]?.id ?? "", params: defaultsOf(list, list[0]?.id ?? "") }));
      })
      .catch((err) => live && setStrategiesError(errorText(err, t("backtestLab.errors.requestFailed"))));
    // Without the catalogue the chart still draws; only the indicator picker is absent.
    api.getIndicatorCatalogue()
      .then((list) => live && setCatalogue(list.filter((i) => i.placement === "overlay")))
      .catch(() => {});
    return () => { live = false; };
  }, [t]);

  useEffect(() => {
    const client = getStreamClient();
    const off = client.on((envelope) => {
      if (envelope.type.startsWith("replay-") || envelope.type === "replay_stopped") {
        setReplayStatus(envelope.type);
      }
    });
    return off;
  }, []);

  const update = (patch: Partial<SetupValues>) => {
    if (patch.capital !== undefined) setCapitalError(null);
    setValues((v) => {
      const next = { ...v, ...patch };
      if (patch.style && patch.style !== v.style) {
        Object.assign(next, { interval: STYLE_PRESETS[patch.style].interval }, windowDates(patch.style));
      }
      if (patch.strategyId !== undefined && patch.strategyId !== v.strategyId) next.params = defaultsOf(strategies, patch.strategyId);
      return next;
    });
  };

  // One request at a time, the next scheduled after each answer, so responses cannot arrive out of order.
  const pollRun = useCallback((id: string) => {
    const tick = async () => {
      try {
        const next = await api.getRun(id);
        if (activeRun.current !== id) return;
        setRun(next);
        if (next.status !== "completed" && next.status !== "failed") pollTimer.current = setTimeout(() => void tick(), 1000);
      } catch (err) {
        if (activeRun.current !== id) return;
        setError(errorText(err, t("backtestLab.errors.runLookupFailed")));
      }
    };
    void tick();
  }, [t]);

  const clearResults = () => {
    stopPolling();
    setRun(null);
    setSubmitted(null);
    setBars([]);
    setIndicatorSeries({});
    setSelectedDay(null);
    setError(null);
    setChartError(null);
    setIndicatorError(null);
  };

  const onSubmit = async () => {
    const strategy = strategies?.find((s) => s.id === values.strategyId);
    if (!strategy) return;
    const capital = Number(values.capital.trim());
    if (!(capital > 0 && Number.isFinite(capital))) {
      setCapitalError(t("backtestLab.capitalInvalid"));
      return;
    }
    const symbol = values.symbol.trim().toUpperCase() || "RELIANCE";
    const body = planFor(values.style, {
      strategyId: strategy.id,
      // A blank input sends the server default; anything else goes as typed and the server validates it.
      params: Object.fromEntries(strategy.params.map((p) => [p.name, (values.params[p.name] ?? "") === "" ? p.default : Number(values.params[p.name])])),
      universe: [`NSE:${symbol}`],
      initialCapital: capital,
      sizing: {},
      interval: values.interval,
      from: istEpoch(values.fromDate, false),
      to: istEpoch(values.toDate, true),
    });
    clearResults();
    const pending = `pending:${Date.now()}:${Math.random()}`;
    activeRun.current = pending;
    setSubmitting(true);
    setTab("chart");
    try {
      const accepted = await api.submitRun(body);
      if (activeRun.current !== pending) return; // reset, resubmitted or unmounted meanwhile
      activeRun.current = accepted.run_id;
      setSubmitted({ body, symbol });
      setRun({ run_id: accepted.run_id, status: accepted.status, mode: accepted.mode, fill_model: accepted.fill_model });
      pollRun(accepted.run_id);
    } catch (err) {
      if (activeRun.current === pending) setError(errorText(err, t("backtestLab.errors.submitFailed")));
    } finally {
      setSubmitting(false);
    }
  };

  const done = run?.status === "completed";

  useEffect(() => {
    if (!done || !submitted) return;
    const ctrl = new AbortController();
    const { body } = submitted;
    // Market history speaks Timeframe values ("1d"); a research run says "D".
    const timeframe = body.interval === "D" ? "1d" : body.interval;
    api.getChartHistory(`NSE:${submitted.symbol}`, { interval: timeframe, from: body.from ?? undefined, to: body.to ?? undefined }, ctrl.signal)
      .then((res) => setBars(res.bars.map((b) => ({ ...b, time: String(b.time) }))))
      .catch((err) => { if (!ctrl.signal.aborted) setChartError(errorText(err, t("backtestLab.errors.requestFailed"))); });
    return () => ctrl.abort();
  }, [done, submitted, t]);

  useEffect(() => {
    setIndicatorError(null);
    if (!done || !submitted || picked.length === 0) {
      setIndicatorSeries({});
      return;
    }
    const ctrl = new AbortController();
    const { body, symbol } = submitted;
    Promise.all(picked.map((id) => api.computeIndicator(
      { exchange: "NSE", symbol, interval: body.interval, from: body.from, to: body.to, id },
      ctrl.signal,
    )))
      .then((parts) => setIndicatorSeries(Object.assign({}, ...parts)))
      .catch((err) => { if (!ctrl.signal.aborted) setIndicatorError(errorText(err, t("backtestLab.errors.requestFailed"))); });
    return () => ctrl.abort();
  }, [done, submitted, picked, t]);

  const levels = useMemo(() => entryLevels(run), [run]);
  // Stable arrays: EquityChart rebuilds (dropping the user's zoom) whenever it is handed new ones.
  const equityAxis = useMemo(() => istAxis(run?.equity_curve) ?? [], [run]);
  const benchmarkAxis = useMemo(() => istAxis(run?.benchmark_curve), [run]);

  const tabs: LabTab[] = [
    {
      id: "chart",
      label: t("backtestLab.tabs.chart"),
      render: (p) => (
        <div className="space-y-2 p-4">
          {[chartError, indicatorError].map((message, i) => (message ? (
            <p key={i} role="alert" className="text-sm text-danger">{t("backtestLab.chartFailed", { message })}</p>
          ) : null))}
          {p.bars.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("backtestLab.noBars")}</p>
          ) : (
            <CandlestickChart
              data={p.bars}
              markers={p.run.trade_markers}
              levels={levels}
              indicators={p.indicatorSeries}
              serverIndicatorsOnly
              height={460}
            />
          )}
        </div>
      ),
    },
    {
      id: "equity",
      label: t("backtestLab.tabs.equity"),
      render: (p) => (
        <div className="p-4">
          <EquityChart data={equityAxis} benchmark={benchmarkAxis} height={300} />
          <RiskDrawdownPanel episodes={p.run.drawdown_episodes} />
        </div>
      ),
    },
    {
      id: "trades",
      label: t("backtestLab.tabs.trades"),
      render: (p) => <TradesTab trips={p.run.round_trips ?? []} onOpenDay={p.onSelectDay} />,
    },
  ];
  const active = tabs.find((x) => x.id === tab) ?? tabs[0];

  const client = () => getStreamClient();
  const replayInstrument = `NSE:${values.symbol.trim().toUpperCase() || "RELIANCE"}`;
  const failure = error ?? (run?.status === "failed" ? run.error?.message ?? run.status : null);

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
      <header className="border-b pb-4">
        <h1 className="text-2xl font-semibold">{t("backtestLab.title")}</h1>
        <p className="mt-1 text-sm text-muted-foreground">{t("backtestLab.subtitle")}</p>
      </header>

      <SetupBar
        values={values}
        strategies={strategies}
        strategiesError={strategiesError}
        capitalError={capitalError}
        submitting={submitting}
        onChange={update}
        onSubmit={() => void onSubmit()}
        onReset={clearResults}
      />

      {run ? (
        <p data-testid="lab-status" className="text-sm text-muted-foreground">
          {t("backtestLab.status", {
            id: run.run_id,
            status: run.status,
            bars: run.bars_used ?? "—",
            source: run.source ?? "—",
            fillModel: run.fill_model ?? "—",
          })}
        </p>
      ) : null}

      {failure ? (
        <div role="alert" className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger">
          <AlertCircle className="mt-0.5 h-4 w-4" aria-hidden="true" /> {failure}
        </div>
      ) : null}

      {done && run ? (
        <section className="space-y-4">
          {run.metrics ? (
            <div className="grid gap-3 lg:grid-cols-2">
              {(Object.keys(LAB_METRIC_GROUPS) as (keyof typeof LAB_METRIC_GROUPS)[]).map((group) => (
                <section key={group} className="space-y-1">
                  <h2 className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{t(`backtestLab.groups.${group}`)}</h2>
                  <MetricsCard metrics={run.metrics!} keys={LAB_METRIC_GROUPS[group]} />
                </section>
              ))}
            </div>
          ) : null}

          {catalogue.length ? (
            <div role="group" aria-label={t("backtestLab.indicators")} className="flex max-h-24 flex-wrap items-center gap-x-3 gap-y-1 overflow-y-auto text-xs">
              <span className="font-medium text-muted-foreground">{t("backtestLab.indicators")}</span>
              {catalogue.map((entry) => (
                <label key={entry.id} className="inline-flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={picked.includes(entry.id)}
                    onChange={(e) => setPicked((prev) => (e.target.checked ? [...prev, entry.id] : prev.filter((id) => id !== entry.id)))}
                  />
                  {entry.name}
                </label>
              ))}
            </div>
          ) : null}

          <div className="rounded-xl border bg-card shadow-sm">
            <div className="flex flex-wrap items-center gap-1 border-b p-2">
              <div role="tablist" className="flex flex-wrap items-center gap-1">
                {tabs.map(({ id, label }) => (
                  <button
                    key={id}
                    id={`lab-tab-${id}`}
                    type="button"
                    role="tab"
                    aria-selected={active.id === id}
                    aria-controls="lab-tabpanel"
                    onClick={() => setTab(id)}
                    className={cn(
                      "rounded-md px-3 py-1.5 text-sm transition-colors",
                      active.id === id ? "bg-primary/10 font-medium text-primary" : "text-muted-foreground hover:bg-muted/60",
                    )}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {selectedDay ? (
                <span data-testid="lab-selected-day" className="ms-auto text-xs text-muted-foreground">
                  {t("backtestLab.selectedDay", { day: selectedDay })}
                </span>
              ) : null}
            </div>
            <div id="lab-tabpanel" role="tabpanel" aria-labelledby={`lab-tab-${active.id}`}>
              {active.render({ run, bars, indicatorSeries, selectedDay, onSelectDay: setSelectedDay })}
            </div>
          </div>
        </section>
      ) : null}

      <section className="rounded-xl border bg-card p-5 shadow-sm" aria-label="Replay controls">
        <h2 className="font-semibold">Replay clock</h2>
        <p className="mt-1 text-sm text-muted-foreground">
          Clock commands go over the stream connection for {replayInstrument}; stop is terminal and
          answers with a sequenced replay-stopped frame. Last replay event: {replayStatus}
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <button type="button" className="rounded-md bg-primary px-3 py-1.5 text-sm text-primary-foreground" onClick={() => client().replayStart({ instrument: replayInstrument, interval: "5m" })}>Start replay</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm" onClick={() => client().replayPause()}>Pause</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm" onClick={() => client().replayResume()}>Resume</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm" onClick={() => client().replayStep()}>Step</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm" onClick={() => client().replaySpeed(2)}>Speed 2x</button>
          <button type="button" className="rounded-md border px-3 py-1.5 text-sm text-danger" onClick={() => client().replayStop()}>Stop replay</button>
        </div>
      </section>
    </div>
  );
}

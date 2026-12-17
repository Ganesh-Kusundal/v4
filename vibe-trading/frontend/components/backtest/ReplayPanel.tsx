import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, type PriceBar, type RoundTrip } from "@/lib/api";
import { getStreamClient } from "@/lib/stream";
import { revealUpTo, tradingDaysOf } from "@/lib/backtestStyles";
import { formatIstTime, formatMetricVal } from "@/lib/formatters";
import { CandlestickChart, type TradeLevel } from "@/components/charts/CandlestickChart";
import type { LabTabProps } from "@/pages/BacktestingLab";
import { cn } from "@/lib/utils";

const SPEEDS = [1, 2, 5, 10];
const SCRUB_SETTLE_MS = 300;
const dayOf = (sec: number) => tradingDaysOf([sec])[0];
const istMidnight = (day: string) => Date.parse(`${day}T00:00:00+05:30`) / 1000;
const istOpen = (day: string) => Date.parse(`${day}T09:15:00+05:30`) / 1000;

export interface ReplayPanelProps extends LabTabProps {
  /** "NSE:SYMBOL" the run traded. */
  instrument: string;
  /** The run's interval as planFor sent it ("1m", "5m", "15m" or "D"). */
  interval: string;
  /** The page's stop/target levels: one per entry fill, `until` = its trip's exit. */
  levels: TradeLevel[];
}

interface DayEvent { time: number; exit: boolean; trip: RoundTrip }

/**
 * Day replay. The server's replay clock (closed `bar` frames of our replay run) decides how far the day
 * has played; the chart, markers, levels, indicators and side list are the run's own data cut at that
 * clock. Nothing is traded and nothing is computed: the panel sends only `replay-*` commands.
 */
export function ReplayPanel({ run, bars, indicatorSeries, selectedDay, onSelectDay, instrument, interval, levels }: ReplayPanelProps) {
  const { t } = useTranslation();
  const client = getStreamClient();
  // The server replays intraday intervals only: a daily run plays its day on 5m bars.
  const daily = interval === "D";
  const replayInterval = daily ? "5m" : interval;
  const days = useMemo(() => tradingDaysOf(bars.map((b) => Number(b.time))), [bars]);
  const day = selectedDay && days.includes(selectedDay) ? selectedDay : days[0] ?? null;

  // The day's bars at the replay interval: the run's own, or for a daily run the day's 5m bars from the same history client.
  const [fetched, setFetched] = useState<{ day: string; bars: PriceBar[] } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  useEffect(() => {
    if (!daily || !day) return;
    const ctrl = new AbortController();
    setLoadError(null);
    api.getChartHistory(instrument, { interval: "5m", from: istMidnight(day), to: istMidnight(day) + 86399 }, ctrl.signal)
      .then((res) => setFetched({ day, bars: res.bars.map((b) => ({ ...b, time: String(b.time) })) }))
      .catch((err) => { if (!ctrl.signal.aborted) setLoadError(err instanceof Error ? err.message : t("backtestLab.errors.requestFailed")); });
    return () => ctrl.abort();
  }, [daily, day, instrument, t]);
  const slots = useMemo<PriceBar[] | null>(() => {
    if (!day) return [];
    if (daily) return fetched?.day === day ? fetched.bars : null;
    return bars.filter((b) => dayOf(Number(b.time)) === day);
  }, [daily, day, fetched, bars]);

  const [clock, setClock] = useState<number | null>(null); // time of the latest bar the replay has closed
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [notice, setNotice] = useState<{ alert: boolean; text: string } | null>(null);
  // Our replay run. Every start is answered in order by `replay-started` (or a run-less `replay-error`),
  // so only the answer to the latest start names our run; frames of any other run are stale and dropped.
  const sess = useRef({ sent: 0, seen: 0, live: false, runId: null as string | null });
  const settle = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latestSlots = useRef(slots);
  latestSlots.current = slots;

  const stopServer = () => {
    // Only while a run of ours is live: the server refuses a second stop of a stopped run.
    if (sess.current.live) client.replayStop();
    sess.current.live = false;
    sess.current.runId = null;
  };
  const begin = (at: number, paused: boolean) => {
    client.replayStart({ instrument, interval: replayInterval, start_time: at, speed, ...(paused ? { paused } : {}) });
    Object.assign(sess.current, { sent: sess.current.sent + 1, live: true, runId: null });
    setNotice(null);
  };
  const fail = (message: unknown) => {
    setPlaying(false);
    setNotice({ alert: true, text: t("backtestLab.replay.failed", { message: String(message ?? "") }) });
  };

  useEffect(() => {
    const off = client.on(({ type, payload }) => {
      if (type !== "bar" && !type.startsWith("replay-")) return;
      const s = sess.current;
      const runId = typeof payload.run_id === "string" ? payload.run_id : null;
      if (type === "replay-started" || (type === "replay-error" && !runId && s.seen < s.sent)) {
        s.seen += 1;
        if (s.seen !== s.sent || !s.live) return; // the answer to a start we have since replaced or stopped
        if (runId && type === "replay-started") s.runId = runId;
        else {
          s.live = false;
          fail(payload.message);
        }
        return;
      }
      if (type === "replay-error" && !runId) {
        // The server has no run any more (a command reached it after the run ended).
        if (s.runId) {
          Object.assign(s, { live: false, runId: null });
          fail(payload.message);
        }
        return;
      }
      if (!s.runId || runId !== s.runId) return;
      if (type === "bar") {
        if (payload.closed !== true) return;
        const time = Number(payload.time);
        const last = latestSlots.current?.at(-1);
        if (latestSlots.current?.length === 0) {
          stopServer();
          setPlaying(false);
        } else if (last && time >= Number(last.time)) {
          // The server plays on into the following days; the day is over at its last bar.
          setClock(Number(last.time));
          stopServer();
          setPlaying(false);
          setNotice({ alert: false, text: t("backtestLab.replay.finished") });
        } else setClock(time);
      } else if (type === "replay-paused") setPlaying(false);
      else if (type === "replay-resumed") setPlaying(true);
      else if (type === "replay-done" || type === "replay-stopped") {
        Object.assign(s, { live: false, runId: null });
        setPlaying(false);
      } else if (type === "replay-error") {
        Object.assign(s, { live: false, runId: null });
        fail(payload.message);
      }
    });
    const offStatus = client.onStatus((status) => {
      if (status !== "reconnecting") return;
      // The server ends a connection's replay with the connection; unanswered starts will never be answered.
      const wasLive = sess.current.live;
      sess.current = { sent: 0, seen: 0, live: false, runId: null };
      if (wasLive) {
        setPlaying(false);
        setNotice({ alert: true, text: t("backtestLab.replay.closed") });
      }
    });
    return () => {
      off();
      offStatus();
      if (settle.current) clearTimeout(settle.current);
      stopServer();
    };
    // Mounted once per run (the page keys the tab by run id); the handlers read refs.
  }, []);

  const ready = !!slots && slots.length > 0;
  const shown = clock == null || !slots ? [] : slots.filter((b) => Number(b.time) <= clock);
  const restartAt = (paused: boolean) => {
    const next = clock == null || !slots ? undefined : slots.find((b) => Number(b.time) > clock);
    if (next && day) begin(Number(next.time), paused);
    else if (day) {
      setClock(null);
      begin(istOpen(day), paused);
    }
  };

  const play = () => {
    if (sess.current.live) client.replayResume();
    else restartAt(false);
    setPlaying(true);
  };
  const pause = () => {
    if (sess.current.live) client.replayPause();
    setPlaying(false);
  };
  const step = () => {
    if (!sess.current.live) restartAt(true);
    client.replayStep();
    setPlaying(false);
  };
  const stop = () => {
    stopServer();
    setPlaying(false);
    setClock(null);
    setNotice(null);
  };
  const changeSpeed = (next: number) => {
    setSpeed(next);
    if (sess.current.live) client.replaySpeed(next);
  };
  const changeDay = (next: string) => {
    const wasLive = sess.current.live;
    stopServer();
    setClock(null);
    setNotice(null);
    onSelectDay(next);
    if (wasLive) begin(istOpen(next), !playing);
  };
  // A server seek restarts with the run's first speed and cannot reach bars before the run's first one,
  // so a scrub replaces the run with one that starts at the chosen bar (after the thumb settles).
  const scrub = (count: number) => {
    if (!slots) return;
    stopServer();
    setNotice(null);
    setClock(count > 0 ? Number(slots[count - 1].time) : null);
    if (settle.current) clearTimeout(settle.current);
    if (count >= slots.length) {
      setPlaying(false);
      return;
    }
    const at = Number(slots[count].time);
    settle.current = setTimeout(() => begin(at, !playing), SCRUB_SETTLE_MS);
  };

  const dayStart = day ? istMidnight(day) : 0;
  const onDay = (sec: number) => !!day && dayOf(sec) === day;
  // A fill is marked on the shown bar that contains it: the last bar at or before it, else the first
  // (a daily run stamps its fills 00:00 IST).
  const barOf = (sec: number) => shown.reduce((at, b) => (Number(b.time) <= sec ? Number(b.time) : at), Number(shown[0]?.time));
  const markers = clock == null ? [] : (run.trade_markers ?? [])
    .filter((m) => onDay(Number(m.time)) && Number(m.time) <= clock)
    .map((m) => ({ ...m, time: String(barOf(Number(m.time))) }));
  const shownLevels = clock == null ? [] : revealUpTo(levels, clock).filter((l) => l.until == null || l.until >= dayStart);
  const events: DayEvent[] = clock == null ? [] : (run.round_trips ?? [])
    .flatMap((trip) => [
      ...(onDay(trip.entry_time) && trip.entry_time <= clock ? [{ time: trip.entry_time, exit: false, trip }] : []),
      ...(onDay(trip.exit_time) && trip.exit_time <= clock ? [{ time: trip.exit_time, exit: true, trip }] : []),
    ])
    .sort((a, b) => a.time - b.time);
  // Display filtering of server rows: the day's round trips closed by the clock, their own gross_pnl added up. Nothing else is derived.
  const dayPnl = events.reduce((sum, e) => (e.exit ? sum + e.trip.gross_pnl : sum), 0);

  const total = slots?.length ?? 0;
  const position = t("backtestLab.replay.positionValue", { shown: shown.length, total });
  const button = "rounded-md border px-3 py-1.5 text-sm disabled:opacity-50";

  return (
    <div className="grid gap-4 p-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <div className="min-w-0 space-y-3">
        <div role="group" aria-label={t("backtestLab.replay.controls")} className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            {t("backtestLab.replay.day")}
            <select value={day ?? ""} onChange={(e) => changeDay(e.target.value)} className="rounded-md border bg-background px-2 py-1.5 text-sm text-foreground">
              {days.map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
          </label>
          {playing ? (
            <button type="button" className={button} onClick={pause}>{t("backtestLab.replay.pause")}</button>
          ) : (
            <button type="button" className={cn(button, "bg-primary text-primary-foreground")} onClick={play} disabled={!ready}>{t("backtestLab.replay.play")}</button>
          )}
          <button type="button" className={button} onClick={step} disabled={!ready}>{t("backtestLab.replay.step")}</button>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            {t("backtestLab.replay.speed")}
            <select value={speed} onChange={(e) => changeSpeed(Number(e.target.value))} className="rounded-md border bg-background px-2 py-1.5 text-sm text-foreground">
              {SPEEDS.map((n) => <option key={n} value={n}>{n}×</option>)}
            </select>
          </label>
          <button type="button" className={cn(button, "text-danger")} onClick={stop}>{t("backtestLab.replay.stop")}</button>
        </div>
        <div className="flex items-center gap-3 text-xs text-muted-foreground">
          <label htmlFor="replay-position">{t("backtestLab.replay.position")}</label>
          <input
            id="replay-position"
            type="range"
            min={0}
            max={total}
            value={shown.length}
            disabled={!ready}
            aria-valuetext={position}
            onChange={(e) => scrub(Number(e.target.value))}
            className="flex-1"
          />
          <span className="tabular-nums">{position}</span>
        </div>
        {notice ? (
          <p role={notice.alert ? "alert" : "status"} className={cn("text-sm", notice.alert ? "text-danger" : "text-muted-foreground")}>{notice.text}</p>
        ) : null}
        {loadError ? <p role="alert" className="text-sm text-danger">{t("backtestLab.replay.loadFailed", { message: loadError })}</p> : null}
        {daily ? <p className="text-xs text-muted-foreground">{t("backtestLab.replay.dailyNote")}</p> : null}
        {slots?.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("backtestLab.replay.noBars")}</p>
        ) : shown.length === 0 ? (
          <p className="text-sm text-muted-foreground">{slots ? t("backtestLab.replay.idle") : t("backtestLab.replay.loading")}</p>
        ) : (
          <CandlestickChart
            data={shown}
            markers={markers}
            levels={shownLevels}
            indicators={daily ? undefined : indicatorSeries}
            serverIndicatorsOnly
            height={420}
          />
        )}
      </div>
      <aside className="space-y-2">
        <p data-testid="replay-day-pnl" className="text-sm font-medium">
          {t("backtestLab.replay.dayPnl")}{" "}
          <span className={cn("font-mono tabular-nums", dayPnl > 0 ? "text-success" : dayPnl < 0 ? "text-danger" : "")}>{formatMetricVal("net_profit", dayPnl)}</span>
        </p>
        <p className="text-xs text-muted-foreground">{t("backtestLab.trips.pnlNote")}</p>
        {events.length === 0 ? (
          <p className="text-xs text-muted-foreground">{t("backtestLab.replay.noEvents")}</p>
        ) : (
          <table aria-label={t("backtestLab.replay.events")} className="w-full text-xs">
            <thead>
              <tr className="border-b text-left text-muted-foreground [&_th]:py-1 [&_th]:font-medium">
                <th>{t("backtestLab.replay.time")}</th>
                <th>{t("backtestLab.replay.event")}</th>
                <th className="text-right">{t("backtestLab.replay.price")}</th>
                <th>{t("backtestLab.trips.exitReason")}</th>
                <th className="text-right">{t("backtestLab.trips.pnl")}</th>
              </tr>
            </thead>
            <tbody>
              {events.map((e, i) => (
                <tr key={i} className="border-b last:border-0 [&_td]:py-1">
                  <td className="font-mono">{formatIstTime(e.time)}</td>
                  <td>{e.exit ? t("backtestLab.replay.exit") : t("backtestLab.replay.entry", { side: e.trip.side })}</td>
                  <td className="text-right font-mono tabular-nums">{e.exit ? e.trip.exit_price : e.trip.entry_price}</td>
                  <td>{e.exit ? e.trip.exit_reason ?? "—" : ""}</td>
                  <td className="text-right font-mono tabular-nums">{e.exit ? formatMetricVal("net_profit", e.trip.gross_pnl) : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </aside>
    </div>
  );
}

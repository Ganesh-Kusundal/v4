import type { DrawingDocumentStore } from "openalgo-charts/draw";
import type { Widget } from "openalgo-charts/widget";
import { useEffect, useRef, useState, type MouseEvent } from "react";
import { useTranslation } from "react-i18next";
import { api, type IndicatorCatalogueEntry } from "@/lib/api";
import { getStreamClient } from "@/lib/stream";
import { INTERVALS, type Interval } from "@/lib/workspace/address";
import type { LayoutDoc } from "@/lib/workspace/documents";
import type { WorkspaceDrawings } from "@/lib/workspace/drawings";
import { IndicatorPicker } from "./IndicatorPicker";

const BUTTON = "rounded-md border px-2 py-0.5";
const SAVE_DELAY_MS = 250;
// Both would be worked out in the browser from the bars on screen; volume maths belongs to the backend.
const DROPPED_TOOLS = ["anchored-vwap", "fixed-range-volume-profile"];
// The page owns the stock and the theme, and shows the data notices in the person's language.
// Alerts belong to a later release: the library's own stop with the tab.
const HIDDEN = String.raw`[&_.oac-sym]:!hidden [&_.oac-mobile\_\_symbol]:!hidden [&_.oac-topbar\_\_theme]:!hidden [&_.oac-data-status]:!hidden [&_.oac-topbar\_\_alerts]:!hidden [&_[data-mobile-action=alerts]]:!hidden [&_[data-act=chart-alerts]]:!hidden [&_[data-act^=alert-]]:!hidden`;

/** The arrow keys of the library's menu pass over disabled rows, but would stop at one that is only hidden. */
const skipAlertRows = (host: HTMLElement) =>
  host.querySelectorAll("[data-act=chart-alerts], [data-act^=alert-]").forEach((row) => row.setAttribute("aria-disabled", "true"));

type Study = { instanceId: string; name: string; failed: boolean };
type Chart = { widget: Widget; drawingsKey(id: string): string };
/** `stock` is null when no chart could be built at all: that holds for every stock. */
type Notice = { text: "noHistory" | "chartFailed" | "indicatorsFailed"; stock: string | null };
type Held = { text: "partlyRestored" | "unreadable"; replace(): void };

const split = (id: string) => {
  const at = id.indexOf(":");
  return { exchange: id.slice(0, at), symbol: id.slice(at + 1) };
};

// Imported here and not at the top, so that the library loads only with a chart to show.
const loadLibrary = () =>
  Promise.all([
    import("openalgo-charts/widget"),
    import("openalgo-charts/draw"),
    import("@/lib/workspace/feed"),
    import("@/lib/workspace/indicators"),
    // Null when it fails: the chart then waits, as saving it without the person's indicators would lose them.
    api.getIndicatorCatalogue().catch(() => null),
  ]);

interface Props {
  symbol: string;
  interval: Interval;
  layout: LayoutDoc;
  drawings: WorkspaceDrawings;
  dark: boolean;
  onInterval(interval: Interval): void;
  onLayout(change: Pick<LayoutDoc, "widget" | "shownAgainst">): void;
}

export function PriceChart(props: Props) {
  const { symbol, interval, layout, drawings, dark } = props;
  const { t } = useTranslation();
  const host = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  /** The latest props, for work that finishes after the render that started it. */
  const now = useRef(props);
  now.current = props;
  /** The layout on screen: the one the chart was built from, or the last one it saved. */
  const shown = useRef(layout.widget);
  const pending = useRef<ReturnType<typeof setTimeout>>(undefined);
  const touched = useRef(false);
  const writing = useRef(false);

  const [build, setBuild] = useState(0);
  const [chart, setChart] = useState<Chart | null>(null);
  const [catalogue, setCatalogue] = useState<IndicatorCatalogueEntry[]>([]);
  const [studies, setStudies] = useState<Study[]>([]);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [olderFailed, setOlderFailed] = useState(false);
  /** The page's name for the stock the chart is on. The page can be ahead of it. */
  const [onChart, setOnChart] = useState(symbol);
  const [picking, setPicking] = useState(false);
  /** Set while the saved layout did not come back whole: nothing is saved over it until the person replaces it. */
  const [held, setHeld] = useState<Held | null>(null);
  /** The stock's saved drawings could not be read yet: a new one would only end in a conflict with them. */
  const [locked, setLocked] = useState(false);

  const rebuild = () => {
    // A save still waiting describes the chart that is about to go.
    clearTimeout(pending.current);
    pending.current = undefined;
    setBuild((count) => count + 1);
  };

  useEffect(() => {
    let gone = false;
    let close = () => {};
    const start = async () => {
      const [{ createWidget, stripView, RAIL_GROUPS }, { instrumentDrawingsKey }, { createFeed }, indicators, entries] =
        await loadLibrary();
      if (gone) return;
      if (!entries) return setNotice({ text: "indicatorsFailed", stock: null });
      // Null only for a stock without a name, which the page's address never gives.
      const drawingsKey = (id: string) => instrumentDrawingsKey(split(id)) ?? id;
      let id;
      do {
        id = now.current.symbol;
        await drawings.prime(drawingsKey(id));
        if (gone) return;
      } while (id !== now.current.symbol);
      indicators.registerServerIndicators(entries);

      const { layout, interval, dark } = now.current;
      shown.current = layout.widget;
      touched.current = false;
      let restored = false;
      let blocked = false;
      const restore = (bars: { time: unknown }[]) => {
        if (restored) return;
        const { widget: saved, shownAgainst: at } = layout;
        // The stock on the chart, not the page's: restoring onto another one loads it before its drawings are read.
        const current = { symbol: widget.symbol(), exchange: widget.exchange(), interval: widget.interval() };
        const sameView =
          at?.symbol === `${current.exchange}:${current.symbol}` &&
          at.interval === current.interval &&
          at.lastTime === bars.at(-1)?.time;
        let state = null;
        if (saved) {
          // The drawings have their own document. A copy in the layout would bring back deleted ones.
          const { drawings: _own, ...view } = sameView ? saved.chart : stripView(saved.chart);
          state = { ...saved, ...current, theme: now.current.dark ? ("dark" as const) : ("light" as const), chart: view };
        }
        const report = state && widget.restoreState(state);
        if (!report?.applied) indicators.DEFAULT_INDICATORS.forEach((name) => widget.chart.addIndicator(name));
        // The library leaves out a study it no longer knows, and still says the state was applied.
        const wanted = saved?.chart.indicators?.length ?? 0;
        blocked = !!report && (!report.applied || (report.chart?.indicators ?? wanted) < wanted);
        if (blocked)
          setHeld({
            text: report?.applied ? "partlyRestored" : "unreadable",
            replace: () => {
              blocked = false;
              setHeld(null);
              save();
            },
          });
        restored = true;
      };

      const store: DrawingDocumentStore = {
        get: (key) => drawings.get(key),
        set: (key, value) => {
          writing.current = true;
          const kept = drawings.set(key, value);
          writing.current = false;
          return kept;
        },
        remove: (key) => {
          writing.current = true;
          drawings.remove(key);
          writing.current = false;
        },
      };
      const widget: Widget = createWidget(host.current!, {
        feed: createFeed({
          client: getStreamClient(),
          // Before the bars are drawn, so that the saved view is the first one on screen.
          onFirstLoad: (instrument, loaded, bars) => {
            if (instrument === now.current.symbol && loaded === widget.interval()) restore(bars);
          },
        }),
        ...split(id),
        interval,
        intervals: INTERVALS,
        timezone: "Asia/Kolkata",
        theme: dark ? "dark" : "light",
        drawingScope: "instrument",
        drawingStore: store,
        rail: {
          tools: RAIL_GROUPS.flatMap(({ items = [] }) => items.flatMap(({ tool = [] }) => tool)).filter(
            (tool) => !DROPPED_TOOLS.includes(tool),
          ),
        },
        indicators: false,
        persist: false,
        // Typed letters would change the stock behind the page's back.
        typingNavigation: false,
        loading: { refreshOnBarClose: true, refreshOnGap: true, maxBars: 20_000 },
      });

      const save = () => {
        pending.current = undefined;
        const { chart, ...rest } = widget.getState();
        const { drawings: _own, ...view } = chart;
        const lastTime = widget.dataController?.bars().at(-1)?.time;
        shown.current = { ...rest, chart: view };
        now.current.onLayout({
          widget: shown.current,
          shownAgainst:
            lastTime === undefined
              ? null
              : { symbol: `${rest.exchange}:${rest.symbol}`, interval: rest.interval as Interval, lastTime },
        });
      };
      const changed = () => {
        // Only what a person does is saved: the chart moves itself too, and two open tabs would then always conflict.
        if (!restored || blocked || !touched.current) return;
        clearTimeout(pending.current);
        pending.current = setTimeout(save, SAVE_DELAY_MS);
      };
      const listStudies = () => {
        const next = widget.chart
          .indicators()
          .map((study) => ({ instanceId: study.id, name: study.name, failed: study.dataStatus()?.state === "error" }));
        // The status changes on every live price. Only a different list is worth a render.
        setStudies((old) => (JSON.stringify(old) === JSON.stringify(next) ? old : next));
      };

      widget.on("layout", changed);
      widget.chart.on("pan", changed);
      widget.chart.on("zoom", changed);
      widget.on("interval", ({ interval }) => {
        if (interval !== now.current.interval) now.current.onInterval(interval as Interval);
      });
      widget.on("data", ({ bars, error }) => {
        // Fallback when the first load was not for the stock and interval on screen, so no saved view fits.
        if (!error) restore([]);
        // A refresh that failed leaves its bars on screen, and the library says so itself.
        else if (widget.dataController?.bars().length) return;
        const text = error ? "chartFailed" : bars === 0 ? "noHistory" : null;
        setNotice(text && { text, stock: `${widget.exchange()}:${widget.symbol()}` });
      });
      widget.dataController?.subscribe(({ historyStatus }) => setOlderFailed(historyStatus === "error"));
      widget.chart.on("objects:change", listStudies);
      widget.chart.on("indicatorRemoved", listStudies);
      widget.chart.on("indicator:data-status", listStudies);
      widget.chart.on("draw:tool", ({ tool }) => {
        // Without the rail (see `locked`) there is still the keyboard.
        const { status } = drawings.document(drawingsKey(now.current.symbol)).snapshot;
        if (tool && status === "loading") widget.draw.setTool(null);
      });
      widget.chart.on("contextmenu", () => {
        // The library has just opened its menu and given the first row the focus, which a hidden row cannot take.
        skipAlertRows(host.current!);
        host.current!.querySelector<HTMLElement>('.oac-ctx__row:not([aria-disabled="true"])')?.focus();
      });

      const saveNow = () => {
        if (pending.current === undefined) return;
        clearTimeout(pending.current);
        save();
      };
      const onHide = () => {
        if (document.hidden) saveNow();
      };
      // Capture, so that it runs before the saved document sends what it has.
      document.addEventListener("visibilitychange", onHide, true);
      close = () => {
        document.removeEventListener("visibilitychange", onHide, true);
        saveNow();
        widget.destroy();
      };
      setCatalogue(entries);
      setStudies([]);
      setOlderFailed(false);
      setChart({ widget, drawingsKey });
    };
    start().catch(() => {
      if (!gone) setNotice({ text: "chartFailed", stock: null });
    });
    return () => {
      gone = true;
      close();
      setChart(null);
      setHeld(null);
    };
  }, [build, drawings]);

  // "Load theirs" on the layout.
  useEffect(() => {
    if (layout.widget !== shown.current) rebuild();
  }, [layout.widget]);

  useEffect(() => {
    if (!chart) return;
    const { widget, drawingsKey } = chart;
    const key = drawingsKey(symbol);
    let gone = false;
    let stop = () => {};
    const follow = () => {
      setOnChart(symbol);
      const document = drawings.document(key);
      let { status, value } = document.snapshot;
      setLocked(status === "loading");
      stop = document.subscribe(() => {
        const before = value;
        ({ status, value } = document.snapshot);
        setLocked(status === "loading");
        // "Load theirs", or a late read: the chart asks for drawings only when it loads a stock.
        if (value !== before && !writing.current) rebuild();
      });
    };
    const next = split(symbol);
    if (widget.symbol() === next.symbol && widget.exchange() === next.exchange) follow();
    else
      void drawings.prime(key).then(() => {
        if (gone) return;
        setNotice(null);
        widget.setSymbol(next.symbol, next.exchange);
        follow();
      });
    return () => {
      gone = true;
      stop();
    };
  }, [chart, symbol, drawings]);

  useEffect(() => {
    if (chart && chart.widget.interval() !== interval) chart.widget.setInterval(interval);
  }, [chart, interval]);

  useEffect(() => chart?.widget.setTheme(dark ? "dark" : "light"), [chart, dark]);

  const touch = () => {
    touched.current = true;
  };

  // The library's own list has no translations and offers studies worked out in the browser.
  const openOurs = (event: MouseEvent) => {
    const row = (event.target as Element).closest('[data-act="chart-indicators"]');
    if (!row) return;
    event.stopPropagation();
    row.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    setPicking(true);
  };

  const retry = () => {
    setNotice(null);
    if (chart) void chart.widget.reload();
    else rebuild();
  };
  // Until the chart is on the page's stock it still shows the one before, under the new name.
  const behind = !!chart && onChart !== symbol;
  const shownNotice = notice && (notice.stock ?? symbol) === symbol ? notice.text : null;
  const failed = behind ? [] : studies.filter((study) => study.failed);
  const ticker = split(symbol).symbol;

  return (
    <div className="flex h-full min-h-0 flex-col" onPointerDownCapture={touch} onKeyDownCapture={touch} onWheelCapture={touch}>
      <div
        className="relative flex p-1 text-sm"
        onKeyDown={(event) => {
          if (event.key !== "Escape" || !picking) return;
          setPicking(false);
          opener.current?.focus();
        }}
      >
        <button
          ref={opener}
          type="button"
          className={BUTTON}
          aria-expanded={picking}
          disabled={!chart}
          onClick={() => setPicking(!picking)}
        >
          {t("workspace.indicators")}
        </button>
        {picking && chart && (
          <div
            role="dialog"
            aria-label={t("workspace.indicators")}
            className="absolute start-1 top-full z-50 w-72 rounded-md border bg-background p-2 shadow-lg"
          >
            <IndicatorPicker
              catalogue={catalogue}
              active={studies}
              onAdd={(id) => chart.widget.chart.addIndicator(`server:${id}`)}
              onRemove={(id) => chart.widget.chart.removeIndicator(id)}
            />
          </div>
        )}
      </div>
      <div className="relative min-h-0 flex-1">
        <div
          ref={host}
          aria-busy={behind}
          className={`h-full ${HIDDEN} ${locked ? "[&_.oac-rail]:!hidden" : ""} ${behind ? "invisible" : ""}`}
          onPointerDownCapture={() => setPicking(false)}
          onKeyDownCapture={(event) => skipAlertRows(event.currentTarget)}
          onClickCapture={openOurs}
        />
        {(shownNotice || held || (olderFailed && !behind) || failed.length > 0) && (
          <div role="status" className="absolute end-2 top-12 z-40 grid gap-1 rounded-md border bg-background p-2 text-sm">
            {shownNotice && (
              <div className="flex items-center gap-2">
                <span>{t(`workspace.${shownNotice}`, { symbol: ticker })}</span>
                {shownNotice !== "noHistory" && (
                  <button type="button" className={BUTTON} onClick={retry}>
                    {t("workspace.retry")}
                  </button>
                )}
              </div>
            )}
            {chart && olderFailed && !behind && (
              <div className="flex items-center gap-2">
                <span>{t("workspace.olderFailed")}</span>
                <button type="button" className={BUTTON} onClick={() => void chart.widget.dataController?.loadMore()}>
                  {t("workspace.retry")}
                </button>
              </div>
            )}
            {held && (
              <div className="flex items-center gap-2">
                <span>{t(`workspace.${held.text}`)}</span>
                <button type="button" className={BUTTON} onClick={held.replace}>
                  {t("workspace.replaceIt")}
                </button>
              </div>
            )}
            {chart &&
              failed.map(({ instanceId, name }) => (
                <div key={instanceId} className="flex items-center gap-2">
                  <span>{t("workspace.indicatorFailed", { name })}</span>
                  <button
                    type="button"
                    className={BUTTON}
                    onClick={() =>
                      chart.widget.chart.indicators().find((study) => study.id === instanceId)?.retryData()
                    }
                  >
                    {t("workspace.retry")}
                  </button>
                </div>
              ))}
          </div>
        )}
      </div>
    </div>
  );
}

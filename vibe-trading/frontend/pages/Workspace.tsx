import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type KeyboardEvent, type PointerEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useSearchParams } from "react-router";
import { PriceChart } from "@/components/workspace/PriceChart";
import { SavedNotice } from "@/components/workspace/SavedNotice";
import { StockHeader } from "@/components/workspace/StockHeader";
import { StockList } from "@/components/workspace/StockList";
import { STRIP_INDEXES, WorkspaceTopBar } from "@/components/workspace/WorkspaceTopBar";
import { useSmartPolling } from "@/hooks/useSmartPolling";
import { useStockFacts } from "@/hooks/useStockFacts";
import { useWorkspaceQuotes } from "@/hooks/useWorkspaceQuotes";
import { api, type PortfolioSnapshot } from "@/lib/api";
import { useThemeDark } from "@/lib/theme-store";
import { parseAddress, toSearch, type Interval } from "@/lib/workspace/address";
import { LAYOUT_ID, parseLayout, parseWatchlist, WATCHLIST_ID, type LayoutDoc, type WatchlistDoc } from "@/lib/workspace/documents";
import { WorkspaceDrawings } from "@/lib/workspace/drawings";
import { SavedDocument } from "@/lib/workspace/savedDocument";

// One of each for the app's life, so that a change not yet saved survives leaving the page.
const layoutDocument = new SavedDocument<LayoutDoc>(LAYOUT_ID, parseLayout, {
  v: 1,
  symbol: "NSE:RELIANCE",
  interval: "5m",
  listWidth: 256,
  widget: null,
  shownAgainst: null,
});
const watchlistDocument = new SavedDocument<WatchlistDoc>(WATCHLIST_ID, parseWatchlist, { v: 1, symbols: [] });
const drawings = new WorkspaceDrawings();
/** Every stock shown so far: the drawings of one already left can still fail to save. */
const visited = new Set<string>();

const PORTFOLIO_POLL_MS = 30_000;
const LIST_MIN = 200;
const LIST_MAX = 480;
const LIST_STEP = 16;
const clampWidth = (width: number): number => Math.min(LIST_MAX, Math.max(LIST_MIN, Math.round(width)));

function useMedia(query: string): boolean {
  const subscribe = useCallback(
    (changed: () => void) => {
      const media = window.matchMedia(query);
      media.addEventListener("change", changed);
      return () => media.removeEventListener("change", changed);
    },
    [query],
  );
  return useSyncExternalStore(subscribe, () => window.matchMedia(query).matches);
}

export function Workspace() {
  const { t } = useTranslation();
  const tooNarrow = useMedia("(max-width: 759.98px)");
  if (!tooNarrow) return <WideWorkspace />;
  return (
    <div className="flex flex-col items-start gap-3 p-6">
      <p>{t("workspace.tooNarrow")}</p>
      <Link to="/portfolio" className="text-primary underline">{t("layout.portfolio")}</Link>
      <Link to="/dashboard" className="text-primary underline">{t("layout.dashboard")}</Link>
    </div>
  );
}

/** Waits for the saved layout, so that nothing is drawn from a default first. */
function WideWorkspace() {
  const { t } = useTranslation();
  const { status } = useSyncExternalStore(layoutDocument.subscribe, () => layoutDocument.snapshot);
  const [checked, setChecked] = useState(false);
  useEffect(() => {
    void layoutDocument.load().then(() => setChecked(true));
    void watchlistDocument.load();
  }, []);
  if (checked && status !== "loading") return <LoadedWorkspace />;
  // Still "loading" after the answer: the read failed, and the document tries again by itself.
  return checked ? <p role="alert" className="p-6">{t("connection.requestFailed")}</p> : <div aria-busy="true" className="h-full" />;
}

function LoadedWorkspace() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const address = parseAddress(search);
  const layout = useSyncExternalStore(layoutDocument.subscribe, () => layoutDocument.snapshot);
  const watchlist = useSyncExternalStore(watchlistDocument.subscribe, () => watchlistDocument.snapshot);
  const dark = useThemeDark();
  const stripFits = !useMedia("(max-width: 1180px)");
  const listFits = !useMedia("(max-width: 1000px)");
  const [listOpen, setListOpen] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const [portfolio, setPortfolio] = useState<PortfolioSnapshot | null>(null);
  const [chartBuild, setChartBuild] = useState(0);
  const stocksButton = useRef<HTMLButtonElement>(null);

  const symbol = address.symbol ?? layout.value.symbol;
  const interval = address.interval ?? layout.value.interval;
  visited.add(symbol);

  const show = (nextSymbol: string, nextInterval: Interval) => {
    setRefused(null);
    if (nextSymbol !== symbol || nextInterval !== interval) navigate({ search: toSearch(nextSymbol, nextInterval) });
  };

  // Fill in what the address lacks, in place, so that Back never lands on an address without a stock.
  useEffect(() => {
    if (address.rejected) setRefused(address.rejected);
    if (!address.symbol || !address.interval) navigate({ search: toSearch(symbol, interval) }, { replace: true });
  }, [address.rejected, address.symbol, address.interval, symbol, interval, navigate]);

  useEffect(() => {
    const { value } = layoutDocument.snapshot;
    if (value.symbol !== symbol || value.interval !== interval) layoutDocument.set({ ...value, symbol, interval });
  }, [symbol, interval]);

  // "Load theirs" ends a conflict with another value: go to their stock, then build the chart from their layout.
  const previous = useRef(layout);
  const wantedBuild = useRef(0);
  useEffect(() => {
    const before = previous.current;
    previous.current = layout;
    if (before.status === "conflict" && layout.status === "ready" && before.value !== layout.value) {
      wantedBuild.current += 1;
      show(layout.value.symbol, layout.value.interval);
    }
    if (symbol === layout.value.symbol && interval === layout.value.interval) setChartBuild(wantedBuild.current);
  });

  useSmartPolling(
    () => api.getPortfolio().then((answer) => setPortfolio(answer.snapshot), () => setPortfolio(null)),
    PORTFOLIO_POLL_MS,
    { immediate: true },
  );
  const held = useMemo(
    () => new Set(portfolio?.positions.filter((p) => p.quantity !== 0).map((p) => `${p.market}:${p.symbol}`)),
    [portfolio],
  );

  const unusual = useStockFacts({ unusual: 10 });
  const facts = useStockFacts({ symbols: [symbol] });
  const instruments = useMemo(
    () => [
      ...new Set([
        symbol,
        ...unusual.rows.map((row) => `NSE:${row.symbol}`),
        ...watchlist.value.symbols,
        ...(stripFits ? STRIP_INDEXES : []),
      ]),
    ],
    [symbol, unusual.rows, watchlist.value.symbols, stripFits],
  );
  const { quotes, state, asOf } = useWorkspaceQuotes(instruments);

  const closeList = () => {
    setListOpen(false);
    stocksButton.current?.focus();
  };
  const list = (
    <StockList
      selected={symbol}
      onSelect={(id) => {
        show(id, interval);
        if (!listFits) closeList();
      }}
      watchlist={watchlistDocument}
      held={held}
      unusual={unusual}
      quotes={quotes}
    />
  );
  const width = clampWidth(layout.value.listWidth);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <section aria-label={t("workspace.regions.topBar")} className="flex min-h-10 items-center gap-3 border-b border-border/60 px-3 py-1">
        {!listFits && (
          <button
            ref={stocksButton}
            type="button"
            aria-expanded={listOpen}
            className="rounded-md border px-2 py-1 text-sm"
            onClick={() => setListOpen(!listOpen)}
          >
            {t("workspace.stocks")}
          </button>
        )}
        <WorkspaceTopBar
          portfolio={portfolio}
          quotes={quotes}
          priceState={state}
          asOf={asOf}
          showMarket={stripFits}
          onSelect={(id) => show(id, interval)}
        />
      </section>
      {refused && (
        <p role="alert" className="border-b border-border/60 px-3 py-1 text-sm">
          {t("workspace.nseOnly", { symbol: refused })}
        </p>
      )}
      <SavedNotice document={layoutDocument} />
      {[...visited].map((id) => (
        <DrawingsNotice key={id} id={id} />
      ))}
      <div className="relative flex min-h-0 flex-1">
        {listFits ? (
          <>
            <section
              aria-label={t("workspace.regions.stockList")}
              className="shrink-0 overflow-y-auto p-2"
              style={{ width }}
            >
              {list}
            </section>
            <Divider
              label={t("workspace.regions.stockList")}
              width={width}
              onWidth={(listWidth) => layoutDocument.set({ ...layoutDocument.snapshot.value, listWidth })}
            />
          </>
        ) : (
          listOpen && (
            <section
              aria-label={t("workspace.regions.stockList")}
              className="absolute inset-y-0 start-0 z-40 w-72 overflow-y-auto border-e bg-card p-2 shadow-lg"
              onKeyDown={(event) => event.key === "Escape" && closeList()}
            >
              {list}
            </section>
          )
        )}
        <div className="flex min-w-0 flex-1 flex-col">
          <section aria-label={t("workspace.regions.header")} className="min-h-16 border-b border-border/60 px-3 py-2">
            <StockHeader symbol={symbol} quote={quotes[symbol] ?? null} facts={facts.rows[0] ?? null} />
          </section>
          <section aria-label={t("workspace.regions.chart")} className="min-h-0 flex-1">
            <PriceChart
              key={chartBuild}
              symbol={symbol}
              interval={interval}
              layout={layout.value}
              drawings={drawings}
              dark={dark}
              onInterval={(next) => show(symbol, next)}
              onLayout={(change) => {
                // The chart being replaced must not write its own state over theirs.
                if (chartBuild !== wantedBuild.current) return;
                layoutDocument.set({ ...layoutDocument.snapshot.value, ...change });
              }}
            />
          </section>
        </div>
      </div>
    </div>
  );
}

/** Names the stock, because it may not be the one on screen. */
function DrawingsNotice({ id }: { id: string }) {
  const ticker = id.replace(/^NSE:/, "");
  // The key the chart library saves under. Its own function would bring the library in with the page.
  const document = drawings.document(`NSE:${encodeURIComponent(ticker)}`);
  const { status } = useSyncExternalStore(document.subscribe, () => document.snapshot);
  if (status === "loading" || status === "ready") return null;
  return (
    <div className="flex items-center gap-2 px-3 text-sm">
      <strong>{ticker}</strong>
      <SavedNotice document={document} />
    </div>
  );
}

function Divider({ label, width, onWidth }: { label: string; width: number; onWidth(width: number): void }) {
  const change = (next: number) => {
    if (clampWidth(next) !== width) onWidth(clampWidth(next));
  };
  const isRtl = () => document.documentElement.dir === "rtl";

  const onKeyDown = (event: KeyboardEvent) => {
    const wider = isRtl() ? "ArrowLeft" : "ArrowRight";
    const narrower = isRtl() ? "ArrowRight" : "ArrowLeft";
    const next = { [wider]: width + LIST_STEP, [narrower]: width - LIST_STEP, Home: LIST_MIN, End: LIST_MAX }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    change(next);
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
    const row = event.currentTarget.parentElement!.getBoundingClientRect();
    change(isRtl() ? row.right - event.clientX : event.clientX - row.left);
  };

  return (
    <div
      role="separator"
      tabIndex={0}
      aria-label={label}
      aria-orientation="vertical"
      aria-valuenow={width}
      aria-valuemin={LIST_MIN}
      aria-valuemax={LIST_MAX}
      className="w-1.5 shrink-0 cursor-col-resize touch-none border-e border-border/60 hover:bg-muted focus-visible:bg-primary"
      onKeyDown={onKeyDown}
      onPointerDown={(event) => event.currentTarget.setPointerCapture(event.pointerId)}
      onPointerMove={onPointerMove}
    />
  );
}

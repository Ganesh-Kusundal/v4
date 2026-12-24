import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type KeyboardEvent, type PointerEvent } from "react";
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
import { LAYOUT_ID, parseLayout, parseWatchlist, sameLayout, WATCHLIST_ID, type LayoutDoc, type WatchlistDoc } from "@/lib/workspace/documents";
import { WorkspaceDrawings } from "@/lib/workspace/drawings";
import { SavedDocument } from "@/lib/workspace/savedDocument";

// One of each for the app's life, so that a change not yet saved survives leaving the page.
const layoutDocument = new SavedDocument<LayoutDoc>(
  LAYOUT_ID,
  parseLayout,
  { v: 1, symbol: "NSE:RELIANCE", interval: "5m", listWidth: 256, widget: null, shownAgainst: null },
  sameLayout,
);
const watchlistDocument = new SavedDocument<WatchlistDoc>(WATCHLIST_ID, parseWatchlist, { v: 1, symbols: [] });
const drawings = new WorkspaceDrawings();
/** Every stock shown so far: the drawings of one already left can still fail to save. */
const visited = new Set<string>();

const PORTFOLIO_POLL_MS = 30_000;
const LIST_MIN = 200;
const LIST_MAX = 480;
const LIST_STEP = 16;
const clampWidth = (width: number): number => Math.min(LIST_MAX, Math.max(LIST_MIN, Math.round(width)));

type Fits = "nothing" | "chart" | "list" | "strip";
/** What a workspace this wide has room for; each step has the ones before it too. */
const fitsIn = (width: number): Fits =>
  width < 760 ? "nothing" : width <= 1000 ? "chart" : width <= 1180 ? "list" : "strip";

/** Goes by its own width and not the window's: the app's sidebar takes 48 or 256 px of that. */
export function Workspace() {
  const { t } = useTranslation();
  const outer = useRef<HTMLDivElement>(null);
  const [fits, setFits] = useState<Fits | null>(null);
  useLayoutEffect(() => {
    const element = outer.current!;
    const measure = () => setFits(fitsIn(element.getBoundingClientRect().width));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  // Scrolls by itself, so that nothing inside can change the width that is measured.
  return (
    <div ref={outer} className="h-full overflow-auto">
      {fits === "nothing" ? (
        <div className="flex flex-col items-start gap-3 p-6">
          <p>{t("workspace.tooNarrow")}</p>
          <Link to="/portfolio" className="text-primary underline">{t("layout.portfolio")}</Link>
          <Link to="/dashboard" className="text-primary underline">{t("layout.dashboard")}</Link>
        </div>
      ) : (
        fits && <WideWorkspace listFits={fits !== "chart"} stripFits={fits === "strip"} />
      )}
    </div>
  );
}

type Room = { listFits: boolean; stripFits: boolean };

/** Waits for the saved layout, so that nothing is drawn from a default first. */
function WideWorkspace(room: Room) {
  const { t } = useTranslation();
  const { status } = useSyncExternalStore(layoutDocument.subscribe, () => layoutDocument.snapshot);
  const [checked, setChecked] = useState(false);
  useEffect(() => {
    void layoutDocument.load().then(() => setChecked(true));
    void watchlistDocument.load();
  }, []);
  if (checked && status !== "loading") return <LoadedWorkspace {...room} />;
  // Still "loading" after the answer: the read failed, and the document tries again by itself.
  return checked ? <p role="alert" className="p-6">{t("connection.requestFailed")}</p> : <div aria-busy="true" className="h-full" />;
}

function LoadedWorkspace({ listFits, stripFits }: Room) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const address = parseAddress(search);
  const layout = useSyncExternalStore(layoutDocument.subscribe, () => layoutDocument.snapshot);
  const watchlist = useSyncExternalStore(watchlistDocument.subscribe, () => watchlistDocument.snapshot);
  const dark = useThemeDark();
  const [listOpen, setListOpen] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const [portfolio, setPortfolio] = useState<PortfolioSnapshot | null>(null);
  const [portfolioFailed, setPortfolioFailed] = useState(false);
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

  // "Load theirs" ends a conflict with another value: go to their stock. The chart builds itself again from their layout.
  const previous = useRef(layout);
  useEffect(() => {
    const before = previous.current;
    previous.current = layout;
    if (before.status === "conflict" && layout.status === "ready" && before.value !== layout.value) {
      show(layout.value.symbol, layout.value.interval);
    }
  });

  useSmartPolling(
    () =>
      api.getPortfolio().then(
        (answer) => {
          setPortfolio(answer.snapshot);
          setPortfolioFailed(false);
        },
        () => setPortfolioFailed(true),
      ),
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
  const ownFacts = facts.rows.find((row) => `NSE:${row.symbol}` === symbol) ?? null;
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
            onKeyDown={(event) => event.key === "Escape" && setListOpen(false)}
          >
            {t("workspace.stocks")}
          </button>
        )}
        <WorkspaceTopBar
          portfolio={portfolio}
          portfolioFailed={portfolioFailed}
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
            <StockHeader symbol={symbol} quote={quotes[symbol] ?? null} facts={ownFacts} />
          </section>
          <section aria-label={t("workspace.regions.chart")} className="min-h-0 flex-1">
            <PriceChart
              symbol={symbol}
              interval={interval}
              layout={layout.value}
              drawings={drawings}
              dark={dark}
              onInterval={(next) => show(symbol, next)}
              onLayout={(change) => layoutDocument.set({ ...layoutDocument.snapshot.value, ...change })}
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

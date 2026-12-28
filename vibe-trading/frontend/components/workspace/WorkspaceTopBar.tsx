import type { TFunction } from "i18next";
import { useEffect, useId, useState, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import type { LiveQuote } from "@/hooks/useLiveQuotes";
import { useSmartPolling } from "@/hooks/useSmartPolling";
import type { PriceState } from "@/hooks/useWorkspaceQuotes";
import { api, type InstrumentMatch, type MarketOverviewResponse, type PortfolioSnapshot, type SafetyStatus } from "@/lib/api";
import { GATEWAY_LIVE_INDEX_IDS, gatewayLiveIndexId } from "@/lib/liveIndices";
import { parseAddress } from "@/lib/workspace/address";
import { formatInrCurrency, liveText, UNKNOWN_TEXT } from "../../../shared/format.ts";
import { formatChange } from "./StockHeader";

const NIFTY = GATEWAY_LIVE_INDEX_IDS.NIFTY;
const VIX = GATEWAY_LIVE_INDEX_IDS.INDIAVIX;
/** The page asks for these with its stocks, in one call. */
export const STRIP_INDEXES = [NIFTY, VIX];

const SAFETY_POLL_MS = 15_000;
const SAFETY_TIMEOUT_MS = 10_000;
const MARKET_POLL_MS = 30_000;
const SEARCH_DELAY_MS = 150;
const MAX_MATCHES = 20;

const formatPoints = (value: number): string =>
  value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const formatTime = (ms: number): string =>
  new Date(ms).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata" });

const isNseShare = (match: InstrumentMatch): boolean =>
  match.asset_class === "equity" && parseAddress(new URLSearchParams({ symbol: match.instrument_id })).symbol !== null;

const PRICE_TEXT = { live: "workspace.pricesAsOf", delayed: "workspace.delayed", closed: "workspace.marketClosed" } as const;

export function WorkspaceTopBar({
  portfolio,
  portfolioFailed,
  quotes,
  priceState,
  asOf,
  showMarket,
  onSelect,
}: {
  portfolio: PortfolioSnapshot | null;
  /** The last read failed, so `portfolio` may be old. */
  portfolioFailed: boolean;
  quotes: Record<string, LiveQuote>;
  priceState: PriceState;
  asOf: number | null;
  showMarket: boolean;
  onSelect(id: string): void;
}) {
  const { t } = useTranslation();
  const mode = portfolio?.mode;
  const priceText =
    priceState === "none" ? null : t(PRICE_TEXT[priceState], { time: asOf === null ? UNKNOWN_TEXT : formatTime(asOf) });
  // One line at any width: the search box gives way first, then the two sentences, which keep their whole text for a
  // screen reader and in the tooltip. The figures never shrink.
  return (
    <div className="flex min-w-0 flex-1 items-center gap-3 whitespace-nowrap text-sm">
      <StockSearch onSelect={onSelect} />
      {showMarket && <MarketStrip quotes={quotes} />}
      {priceText && (
        <span title={priceText} className="min-w-0 truncate text-xs tabular-nums text-muted-foreground">
          {priceText}
        </span>
      )}
      {portfolioFailed && (
        <span role="status" title={t("connection.requestFailed")} className="ms-auto min-w-16 max-w-56 truncate text-xs text-warning">
          {t("connection.requestFailed")}
        </span>
      )}
      <div className={`flex shrink-0 items-center gap-3 ${portfolioFailed ? "" : "ms-auto"}`}>
        {(mode === "paper" || mode === "live") && <span className="font-medium">{t(`workspace.${mode}`)}</span>}
        <span className="tabular-nums">
          {t("workspace.cash", { amount: formatInrCurrency(portfolio?.accounts[0]?.broker_account?.balance) })}
        </span>
        <OrdersChip />
      </div>
    </div>
  );
}

function StockSearch({ onSelect }: { onSelect(id: string): void }) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [found, setFound] = useState<{ query: string; matches: InstrumentMatch[] | null }>({ query: "", matches: [] });
  const [active, setActive] = useState(0);
  const listId = useId();
  const query = text.trim();
  // An answer to other text is never offered, so Enter can't pick from it.
  const current = open && query !== "" && found.query === query ? found : null;
  const matches = current?.matches ?? [];

  useEffect(() => {
    if (!query) return;
    const request = new AbortController();
    const finish = (matches: InstrumentMatch[] | null) => {
      if (request.signal.aborted) return;
      setFound({ query, matches });
      setActive(0);
    };
    const timer = setTimeout(() => {
      api.searchInstruments(query, request.signal).then(
        (all) => finish(all.filter(isNseShare).slice(0, MAX_MATCHES)),
        () => finish(null),
      );
    }, SEARCH_DELAY_MS);
    return () => {
      clearTimeout(timer);
      request.abort();
    };
  }, [query]);

  const pick = (match: InstrumentMatch) => {
    setText("");
    onSelect(match.instrument_id);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Escape") setText("");
    if (matches.length === 0) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const next = (active + (event.key === "ArrowDown" ? 1 : matches.length - 1)) % matches.length;
      setActive(next);
      // aria-activedescendant does not scroll the box; jsdom has no scrollIntoView.
      document.getElementById(`${listId}-${next}`)?.scrollIntoView?.({ block: "nearest" });
    } else if (event.key === "Enter") {
      event.preventDefault();
      pick(matches[active]);
    }
  };

  return (
    <div className="relative w-56 min-w-32 shrink-[99]">
      <input
        type="text"
        role="combobox"
        aria-label={t("workspace.search")}
        aria-expanded={matches.length > 0}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={matches.length > 0 ? `${listId}-${active}` : undefined}
        placeholder={t("workspace.search")}
        autoComplete="off"
        className="w-full rounded-md border bg-background px-2 py-1"
        value={text}
        onChange={(event) => {
          setText(event.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => {
          setOpen(false);
          setActive(0);
        }}
        onKeyDown={onKeyDown}
      />
      {current?.matches === null && (
        <p role="alert" className="absolute z-50 mt-1 w-56 whitespace-normal rounded-md border bg-card px-2 py-1">
          {t("workspace.listFailed")}
        </p>
      )}
      {current?.matches?.length === 0 && (
        <p role="status" className="absolute z-50 mt-1 w-56 whitespace-normal rounded-md border bg-card px-2 py-1">
          {t("workspace.noMatch")}
        </p>
      )}
      {matches.length > 0 && (
        <ul
          id={listId}
          role="listbox"
          aria-label={t("workspace.search")}
          className="absolute z-50 mt-1 max-h-64 w-56 overflow-y-auto rounded-md border bg-card p-1 shadow-lg"
        >
          {matches.map((match, index) => (
            <li
              key={match.instrument_id}
              id={`${listId}-${index}`}
              role="option"
              aria-selected={index === active}
              className="cursor-pointer rounded px-2 py-1 aria-selected:bg-muted"
              onMouseEnter={() => setActive(index)}
              // Keeps the focus in the box, which would otherwise close the list before the click.
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => pick(match)}
            >
              {match.symbol}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function MarketStrip({ quotes }: { quotes: Record<string, LiveQuote> }) {
  const { t } = useTranslation();
  const [market, setMarket] = useState<MarketOverviewResponse | null>(null);
  useSmartPolling(
    () => api.getMarketOverview().then(setMarket, () => setMarket(null)),
    MARKET_POLL_MS,
    { immediate: true },
  );

  // A live quote is real even when the overview has no figure of its own.
  const figure = (id: string) => {
    const row = market?.indices.find((index) => gatewayLiveIndexId(index.symbol) === id);
    const quote = quotes[id];
    const last = quote ? formatPoints(quote.ltp) : row && liveText(row, formatPoints(row.last));
    // The overview's change belongs to its own, older price.
    const change = quote ? formatChange(quote.changePct) : row && liveText(row, formatChange(row.change_1d_pct));
    return (
      <>
        <span>{last ?? UNKNOWN_TEXT}</span>
        <span>{change ?? UNKNOWN_TEXT}</span>
      </>
    );
  };

  const breadth = market?.breadth;
  return (
    <div className="flex shrink-0 items-center gap-3 text-xs tabular-nums">
      <span className="flex gap-1.5">
        <span className="text-muted-foreground">Nifty 50</span>
        {figure(NIFTY)}
      </span>
      {breadth && breadth.total > 0 && (
        <span className="flex gap-1.5">
          <span>{t("workspace.up", { count: breadth.advancers })}</span>
          <span aria-hidden="true">·</span>
          <span>{t("workspace.down", { count: breadth.decliners })}</span>
        </span>
      )}
      <span className="flex gap-1.5">
        <span className="text-muted-foreground">{t("workspace.vix")}</span>
        {figure(VIX)}
      </span>
    </div>
  );
}

/** Why orders are blocked, with the reason someone gave for the kill switch. An unknown code is shown as words. */
function blockedReason(t: TFunction, { orders_allowed_reason: code, kill_switch_active, kill_switch_reason }: SafetyStatus): string {
  const given = kill_switch_active ? kill_switch_reason : null;
  const known = code && t(`workspace.blockedReasons.${code}` as never, { defaultValue: "" });
  if (known) return `${t("workspace.ordersBlocked")}: ${known}${given ? ` (${given})` : ""}`;
  const words = (code ?? "").replaceAll("_", " ");
  return [words.charAt(0).toUpperCase() + words.slice(1), given].filter(Boolean).join(": ");
}

/** Says whether orders can go out. It changes nothing itself. */
function OrdersChip() {
  const { t } = useTranslation();
  const [safety, setSafety] = useState<SafetyStatus | null>(null);
  const [open, setOpen] = useState(false);
  const detailId = useId();
  useSmartPolling(
    () => api.getSafety(AbortSignal.timeout(SAFETY_TIMEOUT_MS)).then(setSafety, () => setSafety(null)),
    SAFETY_POLL_MS,
    { immediate: true },
  );

  const allowed = safety?.orders_allowed;
  const text =
    allowed === true
      ? t("workspace.ordersAllowed")
      : allowed === false
        ? `! ${t("workspace.ordersBlocked")}`
        : t("workspace.ordersUnknown");
  return (
    <div className="relative" onKeyDown={(event) => event.key === "Escape" && setOpen(false)}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={detailId}
        className={`shrink-0 rounded-full border px-2.5 py-0.5 text-xs ${allowed === false ? "border-warning text-warning" : ""}`}
        onClick={() => setOpen(!open)}
      >
        {text}
      </button>
      {open && (
        <div id={detailId} className="absolute end-0 z-50 mt-1 w-64 whitespace-normal rounded-md border bg-card p-3 shadow-lg">
          {safety && allowed === false && <p className="mb-1">{blockedReason(t, safety)}</p>}
          <Link to="/runtime" className="text-primary underline">
            {t("workspace.ordersLink")}
          </Link>
        </div>
      )}
    </div>
  );
}

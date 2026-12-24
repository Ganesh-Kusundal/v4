import { useEffect, useState, useSyncExternalStore, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import type { LiveQuote } from "@/hooks/useLiveQuotes";
import type { FactsState } from "@/hooks/useStockFacts";
import { istDate } from "@/hooks/useWorkspaceQuotes";
import { api, type InstrumentMatch } from "@/lib/api";
import type { WatchlistDoc } from "@/lib/workspace/documents";
import type { SavedDocument } from "@/lib/workspace/savedDocument";
import { formatInrCurrency } from "../../../shared/format.ts";
import { SavedNotice } from "./SavedNotice";
import { formatChange } from "./StockHeader";

const LIMIT = 50;
const BUTTON = "rounded-md border px-2 py-0.5 text-sm";

function moveFocus(event: KeyboardEvent<HTMLDivElement>) {
  const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
  const rows = [...event.currentTarget.querySelectorAll<HTMLButtonElement>("[data-row]")];
  const at = rows.indexOf(event.target as HTMLButtonElement);
  if (!step || at < 0) return;
  event.preventDefault();
  rows[at + step]?.focus();
}

// Called before the row goes, so the focus is not dropped with it.
function focusBeside(button: HTMLButtonElement) {
  const li = button.closest("li")!;
  const near = li.nextElementSibling ?? li.previousElementSibling;
  const next = near ? near.querySelector<HTMLButtonElement>("button:last-child") : li.parentElement!.nextElementSibling?.querySelector("button");
  next?.focus();
}

export function StockList({
  selected,
  onSelect,
  watchlist,
  held,
  unusual,
  quotes,
}: {
  selected: string;
  onSelect(id: string): void;
  watchlist: SavedDocument<WatchlistDoc>;
  held: Set<string>;
  unusual: FactsState;
  quotes: Record<string, LiveQuote>;
}) {
  const { t } = useTranslation();
  const { status, value } = useSyncExternalStore(watchlist.subscribe, () => watchlist.snapshot);
  const [full, setFull] = useState(false);
  const [adding, setAdding] = useState(false);
  const [failed, setFailed] = useState(false);

  const add = (ids: string[]) => {
    // Read the document, not the render: it may have changed while a request was out.
    const symbols = watchlist.snapshot.value.symbols;
    const next = [...new Set([...symbols, ...ids])];
    setFull(next.length > LIMIT);
    if (next.length > symbols.length && symbols.length < LIMIT) watchlist.set({ v: 1, symbols: next.slice(0, LIMIT) });
  };

  const remove = (id: string) => {
    setFull(false);
    watchlist.set({ v: 1, symbols: watchlist.snapshot.value.symbols.filter((s) => s !== id) });
  };

  const useNifty50 = async () => {
    setFailed(false);
    try {
      add((await api.getUniverse("nifty50")).map((match) => match.instrument_id));
    } catch {
      setFailed(true);
    }
  };

  const today = istDate();
  const todays = unusual.rows.filter((row) => row.last_date === today);
  const unusualIds = todays.slice(0, 10).map((row) => `NSE:${row.symbol}`);

  const row = (id: string, removable: boolean) => {
    const symbol = id.replace(/^NSE:/, "");
    const quote = quotes[id];
    const change = quote ? quote.changePct : todays.find((r) => r.symbol === symbol)?.day_change_pct;
    return (
      <li key={id} className="flex items-center gap-1">
        <button
          type="button"
          data-row
          aria-current={id === selected || undefined}
          className="flex min-w-0 flex-1 items-baseline gap-2 rounded-md px-2 py-1 text-start text-sm aria-[current]:bg-muted"
          onClick={() => onSelect(id)}
        >
          <span className="flex-1 truncate font-medium">{symbol}</span>
          {held.has(id) && <span className="text-xs">{t("workspace.held")}</span>}
          <span className="tabular-nums">{formatInrCurrency(quote?.ltp)}</span>
          <span className="tabular-nums">{formatChange(change)}</span>
        </button>
        {removable && (
          <button
            type="button"
            className={BUTTON}
            aria-label={t("workspace.remove", { symbol })}
            onClick={(event) => {
              focusBeside(event.currentTarget);
              remove(id);
            }}
          >
            ×
          </button>
        )}
      </li>
    );
  };

  return (
    <div className="flex flex-col gap-3" onKeyDown={moveFocus}>
      <section aria-label={t("workspace.unusualVolume")}>
        <h2 className="text-sm font-semibold">{t("workspace.unusualVolume")}</h2>
        {unusual.status === "failed" && (
          <div role="alert" className="flex flex-wrap items-center gap-2 text-sm">
            <span>{t("workspace.listFailed")}</span>
            <button type="button" className={BUTTON} onClick={unusual.retry}>
              {t("workspace.retry")}
            </button>
          </div>
        )}
        {unusual.status === "ready" && unusualIds.length === 0 && (
          <p className="text-sm">
            {/* Rows come newest day first: none from today means the lake has no data for today yet. */}
            {unusual.rows.length > 0
              ? t("runDetail.positions.asOf", { date: unusual.rows[0].last_date })
              : t("workspace.unusualEmpty")}
          </p>
        )}
        <ul>{unusualIds.map((id) => row(id, false))}</ul>
      </section>

      <section aria-label={t("workspace.watchlist")}>
        <h2 className="text-sm font-semibold">{t("workspace.watchlist")}</h2>
        <SavedNotice document={watchlist} />
        {status === "loading" && <p className="text-sm">{t("settings.loading")}</p>}
        {status !== "loading" && (
          <>
            <ul>{value.symbols.map((id) => row(id, true))}</ul>
            <div className="flex flex-wrap gap-2">
              <button type="button" className={BUTTON} aria-expanded={adding} onClick={() => setAdding(!adding)}>
                {t("workspace.addStock")}
              </button>
              {value.symbols.length === 0 && (
                <button type="button" className={BUTTON} onClick={() => void useNifty50()}>
                  {t("workspace.useNifty50")}
                </button>
              )}
            </div>
            {adding && <AddStock onAdd={(id) => add([id])} />}
          </>
        )}
        {full && <p role="alert" className="text-sm">{t("workspace.watchlistFull")}</p>}
        {failed && <p role="alert" className="text-sm">{t("workspace.listFailed")}</p>}
      </section>
    </div>
  );
}

function AddStock({ onAdd }: { onAdd(id: string): void }) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  // `matches` is null when the search failed.
  const [found, setFound] = useState<{ query: string; matches: InstrumentMatch[] | null }>({ query: "", matches: [] });
  const query = text.trim();
  // An answer to other text is never shown, so "no match" can't appear before the search ends.
  const current = query !== "" && found.query === query ? found : null;

  useEffect(() => {
    if (!query) return;
    const request = new AbortController();
    const finish = (matches: InstrumentMatch[] | null) => {
      if (!request.signal.aborted) setFound({ query, matches });
    };
    api.searchInstruments(query, request.signal).then(
      (all) => finish(all.filter((m) => m.exchange === "NSE" && m.asset_class === "equity")),
      () => finish(null),
    );
    return () => request.abort();
  }, [query]);

  return (
    <div className="mt-1">
      <input
        autoFocus
        type="search"
        aria-label={t("workspace.search")}
        placeholder={t("workspace.search")}
        className="w-full rounded-md border bg-transparent px-2 py-1 text-sm"
        value={text}
        onChange={(event) => setText(event.target.value)}
      />
      {current?.matches === null && <p role="alert" className="text-sm">{t("workspace.listFailed")}</p>}
      {current?.matches?.length === 0 && <p role="status" className="text-sm">{t("workspace.noMatch")}</p>}
      <ul>
        {current?.matches?.map((match) => (
          <li key={match.instrument_id}>
            <button type="button" className="w-full px-2 py-1 text-start text-sm" onClick={() => onAdd(match.instrument_id)}>
              {match.symbol}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

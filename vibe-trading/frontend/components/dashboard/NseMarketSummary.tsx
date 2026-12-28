import { useEffect, useState } from "react";
import { AlertCircle, RefreshCw } from "lucide-react";
import { api, type NseMarket } from "@/lib/api";
import { formatSignedPct } from "@/lib/formatters";
import { cn } from "@/lib/utils";

// Asked separately: NSE answers "opening" in about a second and "summary" in up to nine.
const PARTS = { opening: "Opening and breadth", summary: "Day summary", valuation: "Nifty P/E" } as const;
type Part = keyof typeof PARTS;
const VIEWS = Object.keys(PARTS) as Part[];

type Row = { name: string; symbol?: string; percChange?: number | null; valueCrore?: number | null };

/** What the card reads from NSE's answers. NSE leaves out what it does not have, so all of it is optional. */
type NseData = {
  nseTimestamp?: string;
  benchmark?: { openingGap?: { points?: number | null; direction?: string } | null } | null;
  breadth?: { count?: number | null; advanced?: number | null; declined?: number | null } | null;
  niftyMovers?: { gainers?: Row[]; losers?: Row[] } | null;
  usdInrFutures?: { last?: number | null; expiry?: string } | null;
  sectoral?: { gainers?: Row[]; losers?: Row[] } | null;
  mostActive?: { byValue?: Row[] } | null;
  fiftyTwoWeek?: { newHighs?: number | null; newLows?: number | null } | null;
  date?: string;
  pe?: { current?: number | null; percentile?: number | null } | null;
  window_from?: string;
};

function num(value: number | null | undefined, decimals = 0): string {
  if (value == null) return "—";
  return value.toLocaleString("en-IN", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

function tone(value: number | null | undefined): string {
  if (!value) return "text-muted-foreground";
  return value > 0 ? "text-success" : "text-danger";
}

function Figure({ label, value, note, loading }: { label: string; value: string; note?: string; loading: boolean }) {
  return (
    <div>
      <dt className="text-[11px] text-muted-foreground">{label}</dt>
      {loading ? (
        <dd className="mt-1 h-8 animate-pulse rounded bg-muted/40" />
      ) : (
        <>
          <dd className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-foreground">{value}</dd>
          {note && <dd className="text-[11px] text-muted-foreground">{note}</dd>}
        </>
      )}
    </div>
  );
}

function RowList({ title, rows, loading }: { title: string; rows: Row[]; loading: boolean }) {
  return (
    <div>
      <h3 className="text-[11px] text-muted-foreground">{title}</h3>
      {loading ? (
        <div className="mt-1 h-14 animate-pulse rounded bg-muted/40" />
      ) : rows.length === 0 ? (
        <p className="mt-1 text-xs text-muted-foreground">—</p>
      ) : (
        <ul aria-label={title} className="mt-1 space-y-1 text-xs">
          {rows.map((row) => (
            <li key={row.symbol ?? row.name} className="flex items-baseline justify-between gap-2">
              <span className="truncate text-foreground" title={row.name}>
                {row.symbol ?? row.name}
              </span>
              <span className="shrink-0 font-mono tabular-nums">
                {row.valueCrore != null && (
                  <span className="mr-2 text-muted-foreground">₹{num(row.valueCrore)} cr</span>
                )}
                <span className={tone(row.percChange)}>{formatSignedPct(row.percChange)}</span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** NSE's own market figures. Asks when opened and on Refresh, never on a timer: NSE's terms rule out polling. */
export function NseMarketSummary() {
  const [data, setData] = useState<Partial<Record<Part, NseData>>>({});
  const [errors, setErrors] = useState<Partial<Record<Part, string>>>({});
  const [pending, setPending] = useState<Part[]>(VIEWS);
  const [refreshTick, setRefreshTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setErrors({});
    setPending(VIEWS);
    for (const view of VIEWS) {
      api
        .getNseMarket(view, signal)
        .then((res: NseMarket) => {
          if (!signal.aborted) setData((prev) => ({ ...prev, [view]: res.data as NseData }));
        })
        .catch((err: unknown) => {
          if (signal.aborted) return;
          setErrors((prev) => ({ ...prev, [view]: err instanceof Error ? err.message : "NSE did not answer" }));
        })
        .finally(() => {
          if (!signal.aborted) setPending((prev) => prev.filter((item) => item !== view));
        });
    }
    return () => controller.abort();
  }, [refreshTick]);

  const { opening, summary, valuation } = data;
  const loading = (view: Part) => pending.includes(view) && !data[view];
  const busy = pending.length > 0;
  const failed = VIEWS.filter((view) => errors[view]);

  const gap = opening?.benchmark?.openingGap;
  const breadth = opening?.breadth;
  const yearRange = summary?.fiftyTwoWeek;
  const pe = valuation?.pe;
  const nseTime = opening?.nseTimestamp ?? summary?.nseTimestamp;

  return (
    <div className="space-y-4">
      {failed.length > 0 && (
        <div role="alert" className="space-y-1 text-xs text-danger">
          {failed.map((view) => (
            <p key={view} className="flex items-start gap-1.5">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>
                {PARTS[view]}: {errors[view]}
              </span>
            </p>
          ))}
        </div>
      )}

      <dl className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-5">
        <Figure
          label="Nifty opening gap"
          value={gap?.points == null ? "—" : `${gap.points} points ${gap.direction ?? ""}`.trim()}
          note="against the previous close"
          loading={loading("opening")}
        />
        <Figure
          label="Stocks up and down"
          value={breadth ? `${num(breadth.advanced)} up · ${num(breadth.declined)} down` : "—"}
          note={breadth?.count == null ? undefined : `of ${num(breadth.count)} NSE stocks`}
          loading={loading("opening")}
        />
        <Figure
          label="New 52-week highs and lows"
          value={yearRange ? `${num(yearRange.newHighs)} highs · ${num(yearRange.newLows)} lows` : "—"}
          loading={loading("summary")}
        />
        <Figure
          label="USD/INR futures"
          value={num(opening?.usdInrFutures?.last, 2)}
          note={opening?.usdInrFutures?.expiry && `expiry ${opening.usdInrFutures.expiry}`}
          loading={loading("opening")}
        />
        <Figure
          label="Nifty P/E"
          value={num(pe?.current, 2)}
          note={
            pe?.percentile != null && valuation?.window_from
              ? `higher than on ${num(pe.percentile)}% of days since ${valuation.window_from}`
              : undefined
          }
          loading={loading("valuation")}
        />
      </dl>

      <div className="grid grid-cols-1 gap-4 border-t border-border/60 pt-3 sm:grid-cols-2 xl:grid-cols-4">
        <RowList
          title="Nifty 50 gainers"
          rows={opening?.niftyMovers?.gainers ?? []}
          loading={loading("opening")}
        />
        <RowList title="Nifty 50 losers" rows={opening?.niftyMovers?.losers ?? []} loading={loading("opening")} />
        <RowList
          title="Strongest and weakest sectors"
          rows={[...(summary?.sectoral?.gainers ?? []), ...(summary?.sectoral?.losers ?? [])]}
          loading={loading("summary")}
        />
        <RowList title="Most traded by value" rows={summary?.mostActive?.byValue ?? []} loading={loading("summary")} />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-3">
        <p className="text-[11px] text-muted-foreground">
          Source: NSE{nseTime && `, ${nseTime} IST`}. {valuation?.date && `P/E as of ${valuation.date}. `}For information
          only.
        </p>
        <button
          type="button"
          onClick={() => setRefreshTick((n) => n + 1)}
          disabled={busy}
          aria-label="Refresh NSE figures"
          className="inline-flex items-center gap-1.5 rounded-md border border-border/70 bg-background px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground disabled:opacity-50 whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", busy && "animate-spin")} aria-hidden="true" />
          <span>Refresh</span>
        </button>
      </div>
    </div>
  );
}

import { useEffect, useRef, useState } from "react";
import { AlertCircle, RefreshCw } from "lucide-react";
import { api, type NseMarket } from "@/lib/api";
import { formatSignedPct } from "@/lib/formatters";
import { cn } from "@/lib/utils";

/** What the panel reads from NSE's answers. NSE leaves out what it does not have. */
type Quote = {
  updatedAt?: string;
  stock?: { openPrice?: number | null; preClosePrice?: number | null; volume?: number | null; value?: number | null };
};
type Opening = {
  nseTimestamp?: string;
  benchmark?: { name?: string; open?: number | null; openingGap?: { points?: number | null; direction?: string } | null };
  breadth?: { count?: number | null; advanced?: number | null; declined?: number | null };
};

const READING = { "pre-open": "Pre-open result", open: "Today's open", none: "No figures for today yet" } as const;
const IST_CLOCK = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Kolkata",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

function num(value: number | null | undefined, decimals = 0): string {
  if (value == null) return "—";
  return value.toLocaleString("en-IN", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

/** NSE stamps nine decimals of a second; not every browser reads more than three. */
function istClock(utc: string | undefined): string {
  const at = new Date((utc ?? "").replace(/\.\d+/, ""));
  return Number.isNaN(at.getTime()) ? "" : IST_CLOCK.format(at);
}

function marketLine(opening: Opening): string {
  const { benchmark, breadth } = opening;
  const gap = benchmark?.openingGap;
  return [
    `${benchmark?.name ?? "Nifty 50"} open ${num(benchmark?.open, 2)}` +
      (gap?.points == null ? "" : `, ${gap.points} points ${gap.direction ?? ""} the last close`),
    breadth && `${num(breadth.advanced)} up · ${num(breadth.declined)} down of ${num(breadth.count)} stocks`,
    opening.nseTimestamp && `NSE, ${opening.nseTimestamp} IST`,
  ]
    .filter(Boolean)
    .join(" · ");
}

/**
 * NSE's opening price, gap and volume for each watchlist stock. Asks only when pressed, and
 * only shows: NSE's terms rule out trading on these figures, so scores, sizing and orders
 * never read them.
 */
export function NsePreOpenCheck({ symbols }: { symbols: string[] }) {
  const [quotes, setQuotes] = useState<Record<string, NseMarket>>({});
  const [opening, setOpening] = useState<Opening | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [asked, setAsked] = useState<string[]>([]);
  const [pending, setPending] = useState(0);
  const controller = useRef<AbortController | null>(null);

  useEffect(() => () => controller.current?.abort(), []);

  const check = () => {
    controller.current?.abort();
    controller.current = new AbortController();
    const { signal } = controller.current;
    setQuotes({});
    setOpening(null);
    setErrors({});
    setAsked(symbols);
    setPending(symbols.length + 1);
    const settle = (name: string, question: Promise<NseMarket>, keep: (answer: NseMarket) => void) =>
      question
        .then((answer) => {
          if (!signal.aborted) keep(answer);
        })
        .catch((error: unknown) => {
          if (signal.aborted) return;
          setErrors((prev) => ({ ...prev, [name]: error instanceof Error ? error.message : "NSE did not answer" }));
        })
        .finally(() => {
          if (!signal.aborted) setPending((count) => count - 1);
        });
    void settle("Market line", api.getNseMarket("opening", signal), (answer) => setOpening(answer.data as Opening));
    for (const symbol of symbols) {
      void settle(symbol, api.getNseMarket("quote", signal, symbol), (answer) =>
        setQuotes((prev) => ({ ...prev, [symbol]: answer })),
      );
    }
  };

  const failed = Object.keys(errors);

  return (
    <section aria-label="Pre-open check" className="rounded-lg border border-border/70 bg-card p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-foreground">Pre-open check (NSE)</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {symbols.length === 0
              ? "Add stocks to the watchlist first."
              : "Each watchlist stock's opening price, gap to the last close and volume, as NSE publishes them. The pre-open result arrives after 09:08."}
          </p>
        </div>
        <button
          type="button"
          onClick={check}
          disabled={pending > 0 || symbols.length === 0}
          aria-label="Check watchlist with NSE"
          className="inline-flex items-center gap-1.5 rounded-md border border-border/70 bg-background px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground disabled:opacity-50 whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", pending > 0 && "animate-spin")} aria-hidden="true" />
          <span>{asked.length > 0 ? "Check again" : "Check now"}</span>
        </button>
      </div>

      {failed.length > 0 && (
        <div role="alert" className="space-y-1 text-xs text-danger">
          {failed.map((name) => (
            <p key={name} className="flex items-start gap-1.5">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>
                {name}: {errors[name]}
              </span>
            </p>
          ))}
        </div>
      )}

      {asked.length > 0 && (
        <>
          {opening && <p className="font-mono text-xs tabular-nums text-foreground">{marketLine(opening)}</p>}
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-left text-[11px] text-muted-foreground">
                  <th className="py-1 pr-3 font-normal">Stock</th>
                  <th className="py-1 pr-3 text-right font-normal">Last close</th>
                  <th className="py-1 pr-3 text-right font-normal">Open</th>
                  <th className="py-1 pr-3 text-right font-normal">Gap</th>
                  <th className="py-1 pr-3 text-right font-normal">Volume</th>
                  <th className="py-1 pr-3 text-right font-normal">Value</th>
                  <th className="py-1 font-normal">Reading</th>
                </tr>
              </thead>
              <tbody className="font-mono tabular-nums">
                {asked.map((symbol) => {
                  const answer = quotes[symbol];
                  const quote = answer?.data as Quote | undefined;
                  const phase = answer?.gap?.phase ?? "none";
                  // Until NSE shows today, the quote still holds the day before: show none of it.
                  const stock = phase === "none" ? undefined : quote?.stock;
                  const pct = answer?.gap?.pct;
                  const clock = istClock(quote?.updatedAt);
                  return (
                    <tr key={symbol} className="border-t border-border/60">
                      <th scope="row" className="py-1.5 pr-3 text-left font-sans font-medium text-foreground">
                        {symbol}
                      </th>
                      <td className="py-1.5 pr-3 text-right">{num(stock?.preClosePrice, 2)}</td>
                      <td className="py-1.5 pr-3 text-right">{num(stock?.openPrice, 2)}</td>
                      <td className="py-1.5 pr-3 text-right font-semibold">
                        <span className={pct ? (pct > 0 ? "text-success" : "text-danger") : "text-muted-foreground"}>
                          {formatSignedPct(pct)}
                        </span>
                      </td>
                      <td className="py-1.5 pr-3 text-right">{num(stock?.volume)}</td>
                      <td className="py-1.5 pr-3 text-right">
                        {stock?.value == null ? "—" : `₹${num(stock.value, 2)} cr`}
                      </td>
                      <td className="py-1.5 font-sans text-muted-foreground">
                        {answer
                          ? `${READING[phase]}${phase !== "none" && clock ? ` · ${clock}` : ""}`
                          : errors[symbol]
                            ? "No answer"
                            : "Asking NSE…"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}

      <p className="text-[11px] text-muted-foreground">
        Source: NSE. For information only: scores, sizing and orders do not use these figures.
      </p>
    </section>
  );
}

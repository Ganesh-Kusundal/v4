import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { CandidateFilters, StockCandidate } from "@/lib/intradayEdge";

const PANEL = "rounded-lg border border-border/70 bg-card p-4 space-y-3";
const HEAD = "py-1 pr-3 font-normal";

/** The desk's five gates, as messages name them. */
const GATES: Array<[keyof CandidateFilters, string]> = [
  ["liquidity", "liquidity"],
  ["volatility", "volatility"],
  ["restrictions", "restrictions"],
  ["catalyst", "catalyst"],
  ["technicalSetup", "technical setup"],
];

export function failedGates(candidate: StockCandidate): string[] {
  return GATES.filter(([gate]) => !candidate.filters[gate].passed).map(([, label]) => label);
}

export function isOnWatchlist(candidate: StockCandidate | undefined): boolean {
  return candidate?.status === "FINAL_WATCHLIST" || candidate?.status === "ACTIVE_TRADE";
}

/** What the user vouches for when adding a stock; the server's attestation keys. */
export type Vouched = { circuitProne: false | null; freshNewsConfirmed: boolean };

/**
 * Desk stocks that are not on the watchlist, with the two facts only the user can
 * vouch for. The server never derives circuit status and counts news as fresh only
 * once confirmed, so without these boxes no stock can pass the gates.
 */
export function PendingCandidates({
  candidates,
  onAdd,
}: {
  candidates: StockCandidate[];
  onAdd: (id: string, vouched: Vouched) => void;
}) {
  const [ticked, setTicked] = useState<Record<string, boolean>>({});
  const pending = candidates.filter((c) => !isOnWatchlist(c));
  if (pending.length === 0) return null;

  const box = (c: StockCandidate, key: "circuit" | "news", stored: boolean, label: string, text: string) => {
    const id = `${c.id}:${key}`;
    return (
      <label className="inline-flex items-center gap-1.5 whitespace-nowrap">
        <input
          type="checkbox"
          aria-label={`${c.symbol} ${label}`}
          checked={ticked[id] ?? stored}
          onChange={(e) => setTicked((prev) => ({ ...prev, [id]: e.target.checked }))}
        />
        {text}
      </label>
    );
  };

  return (
    <section aria-label="Not on the watchlist" className={PANEL}>
      <div>
        <h2 className="text-sm font-semibold text-foreground">Not on the watchlist yet</h2>
        <p className="mt-0.5 text-xs text-muted-foreground">
          A stock joins the watchlist only when it passes all five gates. Tick what you have checked yourself, then add
          it; the desk re-checks and says what still fails.
        </p>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-[11px] text-muted-foreground">
              <th className={HEAD}>Stock</th>
              <th className={HEAD}>Fails</th>
              <th className={HEAD}>You confirm</th>
              <th className="py-1 font-normal" />
            </tr>
          </thead>
          <tbody>
            {pending.map((c) => {
              const circuitStored = c.attest?.circuit_prone === false;
              const newsStored = c.attest?.fresh_news_confirmed === true;
              return (
                <tr key={c.id} className="border-t border-border/60">
                  <th scope="row" className="py-1.5 pr-3 text-left font-medium text-foreground">
                    {c.symbol}
                  </th>
                  <td className="py-1.5 pr-3 text-muted-foreground">{failedGates(c).join(", ") || "nothing"}</td>
                  <td className="py-1.5 pr-3">
                    <div className="flex flex-wrap gap-x-4 gap-y-1 text-foreground">
                      {box(c, "circuit", circuitStored, "is not circuit-prone", "Not circuit-prone")}
                      {box(c, "news", newsStored, "news is fresh", "News is fresh")}
                    </div>
                  </td>
                  <td className="py-1.5 text-right">
                    <button
                      type="button"
                      aria-label={`Add ${c.symbol} to the watchlist`}
                      onClick={() =>
                        onAdd(c.id, {
                          circuitProne: (ticked[`${c.id}:circuit`] ?? circuitStored) ? false : null,
                          freshNewsConfirmed: ticked[`${c.id}:news`] ?? newsStored,
                        })
                      }
                      className="rounded-md border border-border/70 bg-background px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground whitespace-nowrap focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
                    >
                      Add to watchlist
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

const STATUS: Record<string, string> = {
  RAW: "Candidate",
  REJECTED: "Rejected",
  FINAL_WATCHLIST: "Watchlist",
  ACTIVE_TRADE: "In trade",
};
const named = (status: string | null | undefined) => (status ? (STATUS[status] ?? status) : "Not on desk");

type Change = { at: string; symbol: string; was?: string | null; now?: string | null };

/** Today's changes to the selection, newest first. Re-read whenever `changeKey` changes. */
export function SelectionLog({ changeKey }: { changeKey: string }) {
  const [entries, setEntries] = useState<Change[] | null>(null);

  useEffect(() => {
    let live = true;
    api
      .getDeskSelectionLog()
      .then((log) => live && setEntries([...(log.entries ?? [])].reverse()))
      .catch(() => live && setEntries(null));
    return () => {
      live = false;
    };
  }, [changeKey]);

  return (
    <section aria-label="Selection changes today" className={PANEL}>
      <h2 className="text-sm font-semibold text-foreground">Selection changes today</h2>
      {!entries?.length ? (
        <p className="text-xs text-muted-foreground">
          {entries ? "No changes yet today." : "The selection log is not available."}
        </p>
      ) : (
        <div className="max-h-56 overflow-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-[11px] text-muted-foreground">
                <th className={HEAD}>Time</th>
                <th className={HEAD}>Stock</th>
                <th className="py-1 font-normal">Change</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((e, i) => (
                <tr key={`${e.at}:${e.symbol}:${i}`} className="border-t border-border/60">
                  <td className="py-1.5 pr-3 font-mono tabular-nums text-muted-foreground">{e.at.slice(11, 16)}</td>
                  <td className="py-1.5 pr-3 font-medium text-foreground">{e.symbol}</td>
                  <td className="py-1.5 text-muted-foreground">
                    {named(e.was)} → {named(e.now)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

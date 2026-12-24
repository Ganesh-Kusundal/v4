import { useEffect, useRef, useState } from "react";
import { useLiveQuotes, type LiveQuote } from "@/hooks/useLiveQuotes";
import { isNseMarketHours, useSmartPolling } from "@/hooks/useSmartPolling";
import { api } from "@/lib/api";
import { quoteFromPayload } from "@/lib/reducers";

export type PriceState = "live" | "delayed" | "closed" | "none";

/** The IST calendar day, "YYYY-MM-DD", as the backend writes `last_date`. */
export const istDate = (ms = Date.now()): string =>
  new Date(ms).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

/** The latest weekday 15:35 IST, where `isNseMarketHours` ends, at or before `now`. */
const lastNseClose = (now = Date.now()): number => {
  let close = Date.parse(`${istDate(now)}T15:35:00+05:30`);
  while (close > now || [0, 6].includes(new Date(close).getUTCDay())) close -= 86_400_000;
  return close;
};

const DOWN_POLL_MS = 5_000;
// Stream frames carry no change %, so it is read again while live to keep it beside a moving price.
const LIVE_REFRESH_MS = 30_000;

/** Stream prices over batch quotes, whichever arrived last. `asOf` is epoch milliseconds. */
export function useWorkspaceQuotes(instruments: string[]): {
  quotes: Record<string, LiveQuote>;
  state: PriceState;
  asOf: number | null;
} {
  const { quotes: streamed, status } = useLiveQuotes(instruments);
  const [quotes, setQuotes] = useState<Record<string, LiveQuote>>({});
  const [tickAt, setTickAt] = useState<number | null>(null);
  const [, setMinute] = useState(0);
  const seen = useRef<Record<string, LiveQuote>>({});
  const readAt = useRef(0);
  const succeeded = useRef({ key: "", at: 0 });
  const key = instruments.join("|");

  const read = async () => {
    if (instruments.length === 0) return;
    const started = Date.now();
    readAt.current = started;
    const response = await api.getBatchQuotes(instruments);
    if (Object.keys(response.errors).length === 0) succeeded.current = { key, at: started };
    setQuotes((previous) => {
      const next = { ...previous };
      for (const [instrument, raw] of Object.entries(response.quotes)) {
        const quote = quoteFromPayload({ instrument, ...raw });
        if (quote) next[quote.instrument] = quote;
      }
      return next;
    });
  };

  useEffect(() => {
    // A failed read leaves the old time on screen; the poll tries again.
    void read().catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  useEffect(() => {
    const fresh = Object.values(streamed).filter((quote) => seen.current[quote.instrument] !== quote);
    seen.current = streamed;
    if (fresh.length === 0) return;
    setQuotes((previous) => {
      const next = { ...previous };
      for (const quote of fresh) {
        const sent = Object.fromEntries(Object.entries(quote).filter(([, value]) => value !== undefined));
        next[quote.instrument] = { ...next[quote.instrument], ...(sent as unknown as LiveQuote) };
      }
      return next;
    });
    // The snapshot on subscribe repeats the last price after the close; that is not a new price.
    if (isNseMarketHours()) setTickAt(Date.now());
  }, [streamed]);

  useSmartPolling(async () => {
    // Re-render so that the open and the close show without a new price.
    setMinute(Math.floor(Date.now() / 60_000));
    const open = isNseMarketHours();
    // After the close, one good read of this list is enough.
    if (!open && succeeded.current.key === key && succeeded.current.at > lastNseClose()) return;
    if ((!open || status === "live") && Date.now() - readAt.current < LIVE_REFRESH_MS) return;
    await read();
  }, DOWN_POLL_MS);

  const times = instruments.map((id) => quotes[id]?.ts).filter((ts): ts is number => ts !== undefined);
  const batchAt = times.length ? Math.max(...times) : null;
  // Stream frames have no time of their own. On a holiday the quoted time is an earlier day's, and wins.
  const tradedToday = batchAt === null || istDate(batchAt) === istDate();
  const asOf = tradedToday && tickAt !== null ? Math.max(batchAt ?? tickAt, tickAt) : batchAt;

  let state: PriceState = status === "live" ? "live" : "delayed";
  if (asOf === null) state = "none";
  else if (!isNseMarketHours() || istDate(asOf) < istDate()) state = "closed";

  return { quotes, state, asOf };
}

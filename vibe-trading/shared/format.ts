/**
 * Cross-tier formatting primitives shared by the backend services and the
 * React frontend. `marketData.ts` re-exports `formatInrCurrency` so backend
 * importers keep their existing path; the frontend imports it from here
 * directly rather than pulling a second INR formatter into `frontend/lib`.
 */

/**
 * ₹ amount with Indian digit grouping (lakh/crore separators). An unknown amount
 * is "—" and never ₹0, so a caller cannot present "nothing was priced" as an
 * empty account; callers that pass a nullable field need no extra guard.
 */
export function formatInrCurrency(
  amount: number | null | undefined,
  decimals = 2,
): string {
  if (amount == null || !Number.isFinite(amount)) return "—";
  const sign = amount < 0 ? "-" : "";
  return `${sign}₹${Math.abs(amount).toLocaleString("en-IN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })}`;
}

/** The API's `source` tag for a number the app made up itself. */
export const SYNTHETIC_SOURCE = "local_sim";

/** The API's `source` tag when live and datalake sources returned no data. */
export const UNAVAILABLE_SOURCE = "unavailable";

/** The API's `source` tag when Core's Parquet datalake served historical bars. */
export const DATALAKE_SOURCE = "datalake";

/** An unpriceable cell is "—", the same mark the rest of the app uses for unknown. */
export const UNKNOWN_TEXT = "—";

/** What a blanked row says instead of a number, so the gap is not read as 0. */
export const UNAVAILABLE_TEXT = "unavailable";

/**
 * True when a market row's numbers are unavailable or synthetic filler rather
 * than live market or datalake data.
 *
 * `GET /api/market/overview` tags every index row with where it came from
 * (`gateway` / `yahoo` / `datalake` are real series, `unavailable` / `local_sim`
 * have no live market quote). Standing design decision — show real data, or say
 * the row is unavailable; never sample data dressed as live.
 */
export function isSyntheticMarketRow(row: { source?: string | null } | null | undefined): boolean {
  return row?.source === SYNTHETIC_SOURCE || row?.source === UNAVAILABLE_SOURCE;
}

/**
 * `text`, or "—" when the row is unavailable/synthetic — the cell form of
 * `isSyntheticMarketRow`, so a caller cannot format a non-live number by accident.
 */
export function liveText(row: { source?: string | null } | null | undefined, text: string): string {
  return isSyntheticMarketRow(row) ? UNKNOWN_TEXT : text;
}

/**
 * How to name a provenance tag to a reader. A gateway-served number is a broker
 * feed, a `YH:` number is Yahoo, `datalake` is Parquet Datalake, `unavailable`
 * is Unavailable, and only `local_sim` is Simulated.
 */
export function provenanceLabel(source: string): string {
  if (source === SYNTHETIC_SOURCE) return "Simulated";
  if (source === UNAVAILABLE_SOURCE) return "Unavailable";
  if (source === DATALAKE_SOURCE) return "Parquet Datalake";
  if (source === "yahoo") return "Yahoo Finance";
  if (source === "gateway") return "Broker feed";
  return source;
}

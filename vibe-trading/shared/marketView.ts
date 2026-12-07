/**
 * Cross-tier view logic for the dashboard's market panels: what a panel is
 * allowed to rank over, given the rows the overview API actually returns.
 *
 * Lives in `shared/` beside `format.ts` so the backend test suite can assert it
 * without a browser — the components that consume it are plain React function
 * components with no test runner installed in this tree.
 */

/** The sector panel's two timeframes. */
export type SectorMetric = "period" | "5d";

/** The minimum a sector row must carry to be rankable. */
export interface RankableSectorRow {
  symbol: string;
  name: string;
  return_period_pct: number;
  return_5d_pct: number;
}

/**
 * The best and worst row of `sectors` on the metric the panel is showing.
 *
 * The summary line under "NSE Sector Performance" is a statement about *sectors*,
 * and it used to be computed from the benchmark breadth extremes instead — which
 * printed `Laggard GOLDBEES.NS -18.6%` (a gold ETF from the benchmark list) under
 * a heading that promises "Nifty sectoral indices ranked by 3M return". The rank
 * is taken over the rows given, so a caller that passes `sectors` can only ever
 * get a sector back. A non-finite return is skipped rather than sorted as NaN; an
 * empty list yields nulls so the caller says "—" instead of naming a winner.
 */
export function rankSectorExtremes<T extends RankableSectorRow>(
  sectors: readonly T[],
  metric: SectorMetric = "period",
): { leader: T | null; laggard: T | null } {
  const value = (row: T) => (metric === "period" ? row.return_period_pct : row.return_5d_pct);
  let leader: T | null = null;
  let laggard: T | null = null;
  for (const row of sectors) {
    if (!Number.isFinite(value(row))) continue;
    if (leader === null || value(row) > value(leader)) leader = row;
    if (laggard === null || value(row) < value(laggard)) laggard = row;
  }
  return { leader, laggard };
}

import { portfolioState } from "./state.ts";
import { entityPersistence } from "./entityPersistence.ts";

/**
 * Portfolio persistence: `portfolioState` in state.ts is the cache; the
 * core entity store (kind `portfolio_state`, single entity `portfolio`
 * holding {settings, connections}) is the truth. The settings + connections
 * doc is small and mutated as a whole, so one document — not per-connection
 * entities — is the right grain. `profiles` is code-defined (the
 * tradex_gateway descriptor), not user state, so it is never persisted and
 * hydration never touches it. Server-owned: on a CAS conflict the remote
 * doc wins.
 */

const PORTFOLIO_ID = "portfolio";

type ConnectionRecord = (typeof portfolioState.connections)[number];

function applyPortfolio(data: Record<string, unknown>): void {
  const { settings, connections } = data;
  if (!settings && !Array.isArray(connections)) return;
  const s = settings as
    | { display_currency?: string; sources?: unknown }
    | undefined;
  if (s && typeof s === "object") {
    if (typeof s.display_currency === "string") {
      portfolioState.settings.display_currency = s.display_currency;
    }
    if (Array.isArray(s.sources)) {
      portfolioState.settings.sources =
        s.sources as typeof portfolioState.settings.sources;
    }
  }
  if (Array.isArray(connections)) {
    portfolioState.connections.length = 0;
    portfolioState.connections.push(
      ...(connections as unknown as ConnectionRecord[]),
    );
  }
}

export function persistPortfolioState(): void {
  entityPersistence.enqueuePut(
    "portfolio_state",
    PORTFOLIO_ID,
    {
      settings: portfolioState.settings,
      connections: portfolioState.connections,
    },
    (_kind, _id, remote) => {
      if (remote) applyPortfolio(remote.data);
    },
  );
}

/**
 * Hydrate portfolio settings and connections from core. A stored `portfolio`
 * row replaces the local settings/connections wholesale (remote wins, same
 * as the CAS conflict path); with no core row the local state is kept — the
 * same localOnly merge paperPersistence applies to accounts with no core
 * counterpart. `profiles` is code-defined and is never overwritten.
 * Returns rows loaded.
 */
export async function hydratePortfolioStateFromCore(): Promise<number> {
  const rows = await entityPersistence.hydrate("portfolio_state");
  if (!rows) return 0;
  const doc = rows.find((r) => r.entity_id === PORTFOLIO_ID);
  if (!doc) return 0;
  applyPortfolio(doc.data);
  return rows.length;
}

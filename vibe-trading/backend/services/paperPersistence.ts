import { paperAccounts, type PaperAccountRecord } from "./state.ts";
import { entityPersistence } from "./entityPersistence.ts";

/**
 * Paper-account persistence: `paperAccounts` in state.ts is the cache; the
 * core entity store (kind `paper_account`, entityId = account id) is the
 * truth. Paper accounts are server-owned — on a CAS conflict the remote
 * record wins and replaces the local one.
 */

function upsertAccount(data: Record<string, unknown>): void {
  const incoming = data as unknown as PaperAccountRecord;
  if (!incoming || typeof incoming.id !== "string") return;
  const idx = paperAccounts.findIndex((a) => a.id === incoming.id);
  if (idx >= 0) paperAccounts[idx] = incoming;
  else paperAccounts.push(incoming);
}

export function persistPaperAccount(account: PaperAccountRecord): void {
  if (!account.id) return;
  entityPersistence.enqueuePut(
    "paper_account",
    account.id,
    account as unknown as Record<string, unknown>,
    (_kind, _id, remote) => {
      if (remote) upsertAccount(remote.data);
    },
  );
}

/**
 * Hydrate paper accounts from core. Core rows replace same-id local rows;
 * local accounts with no core row (the first-boot demo seed, or accounts
 * created while core was unreachable) are kept — the same localOnly merge
 * researchPersistence applies to scheduled runs. Returns rows loaded.
 */
export async function hydratePaperAccountsFromCore(): Promise<number> {
  const rows = await entityPersistence.hydrate("paper_account");
  if (!rows) return 0;
  const coreIds = new Set(rows.map((r) => r.entity_id));
  const localOnly = paperAccounts.filter((a) => !coreIds.has(a.id));
  paperAccounts.length = 0;
  for (const row of rows) upsertAccount(row.data);
  paperAccounts.push(...localOnly);
  return rows.length;
}

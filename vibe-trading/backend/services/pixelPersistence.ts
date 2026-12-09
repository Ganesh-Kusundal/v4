import { pixelOfficeState } from "./state.ts";
import { entityPersistence } from "./entityPersistence.ts";

/**
 * Pixel-office persistence: `pixelOfficeState` in state.ts is the cache; the
 * core entity store (kind `pixel_office`, single entity `board` holding
 * {agents, tasks}) is the truth. The board is small and always mutated as a
 * whole, so one document — not per-task entities — is the right grain.
 * Server-owned: on a CAS conflict the remote board wins.
 */

const BOARD_ID = "board";

function recomputeLoads(): void {
  for (const ag of pixelOfficeState.agents) {
    ag.load = pixelOfficeState.tasks.filter(
      (t) => t.assigned_to === ag.id && t.status !== "completed",
    ).length;
  }
}

function applyBoard(data: Record<string, unknown>): void {
  const { agents, tasks } = data;
  if (!Array.isArray(agents) || !Array.isArray(tasks)) return;
  pixelOfficeState.agents.length = 0;
  pixelOfficeState.agents.push(
    ...(agents as unknown as typeof pixelOfficeState.agents),
  );
  pixelOfficeState.tasks.length = 0;
  pixelOfficeState.tasks.push(
    ...(tasks as unknown as typeof pixelOfficeState.tasks),
  );
  recomputeLoads();
}

export function persistPixelOffice(): void {
  entityPersistence.enqueuePut(
    "pixel_office",
    BOARD_ID,
    {
      agents: pixelOfficeState.agents,
      tasks: pixelOfficeState.tasks,
    },
    (_kind, _id, remote) => {
      if (remote) applyBoard(remote.data);
    },
  );
}

/**
 * Hydrate the pixel-office board from core. A stored `board` row replaces the
 * local agents/tasks wholesale (remote wins, same as the CAS conflict path);
 * with no core row the local seed board is kept — the same localOnly merge
 * paperPersistence applies to accounts with no core counterpart.
 * Returns rows loaded.
 */
export async function hydratePixelOfficeFromCore(): Promise<number> {
  const rows = await entityPersistence.hydrate("pixel_office");
  if (!rows) return 0;
  const board = rows.find((r) => r.entity_id === BOARD_ID);
  if (!board) return 0;
  applyBoard(board.data);
  return rows.length;
}

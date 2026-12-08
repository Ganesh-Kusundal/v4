import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {
  coreSubmitBracket,
  coreSubmitOrder,
  type CoreBracketDto,
  type CoreBracketResult,
  type CorePlainDto,
} from "./coreClient.ts";

/**
 * Shared single-use order proposal store (spec 0006 Task 9, generalized for
 * chat proposals in spec 0007 P4). Intraday Edge registers bracket proposals,
 * the chat `propose_order` tool registers plain proposals. Confirmation is
 * one path, but the proposal is no longer deleted before core answers
 * (Inc2a, Finding 1): one economic-intent idempotency key is minted at
 * registration and the proposal stays in the store until core definitively
 * accepts or rejects. A timeout/transport/no-id outcome marks the proposal
 * `uncertain` instead of discarding it, so a retry reconciles against core
 * under the same key (core replays the recorded receipt) rather than
 * minting a second economic order.
 *
 * Durability: with `ORDER_PROPOSAL_PATH` set the store is mirrored to that
 * JSON file (atomic tmp+rename, same convention as the intraday state file)
 * and reloaded on first use after a restart. Without it the store is
 * in-memory only and a restart loses pending/uncertain intents honestly -
 * callers must not claim restart durability in that configuration.
 */
export type StoredOrderProposalState = "proposed" | "uncertain";

export interface StoredOrderProposal {
  token: string;
  proposalId?: string;
  idempotencyKey: string;
  kind: "bracket" | "plain";
  dto: CoreBracketDto | CorePlainDto;
  source: "intraday" | "chat";
  refId?: string;
  expiresAtMs: number;
  state: StoredOrderProposalState;
}

const proposals = new Map<string, StoredOrderProposal>();
let fileLoaded = false;

function storeFilePath(): string | null {
  const custom = process.env.ORDER_PROPOSAL_PATH?.trim();
  if (custom) return path.resolve(custom);
  // Default persistence (C2): losing uncertain intent keys on restart is a
  // duplicate-order hazard, so the store lives under the gitignored .data/
  // state dir by default instead of memory-only. Tests running outside the
  // app tree get a path under cwd/.data which stays ignored by the app's
  // .gitignore only inside vibe-trading/; set ORDER_PROPOSAL_PATH to a tmp
  // file in tests that need isolation (existing suites already do).
  return path.resolve(process.cwd(), ".data", "order-proposals.json");
}

function persistProposals(): void {
  const filePath = storeFilePath();
  if (!filePath) return;
  try {
    const dir = path.dirname(filePath);
    fs.mkdirSync(dir, { recursive: true });
    const tmpPath = `${filePath}.${process.pid}.tmp`;
    fs.writeFileSync(tmpPath, JSON.stringify([...proposals.values()], null, 2), "utf-8");
    fs.renameSync(tmpPath, filePath);
  } catch {
    // Non-fatal: the in-memory entry still governs this process.
  }
}

function loadProposalsFromFile(): void {
  if (fileLoaded) return;
  fileLoaded = true;
  const filePath = storeFilePath();
  if (!filePath) return;
  try {
    if (!fs.existsSync(filePath)) return;
    const parsed = JSON.parse(fs.readFileSync(filePath, "utf-8")) as unknown;
    if (!Array.isArray(parsed)) return;
    const now = Date.now();
    for (const raw of parsed as StoredOrderProposal[]) {
      // Uncertain intents survive expiry/restart by design (C2): their key
      // is the only thing preventing a duplicate economic order, so they
      // load regardless of the TTL and stay until reconciled. Proposed
      // intents keep the TTL.
      const isUncertain = raw && raw.state === "uncertain";
      if (
        raw &&
        typeof raw.token === "string" &&
        typeof raw.idempotencyKey === "string" &&
        typeof raw.expiresAtMs === "number" &&
        (raw.expiresAtMs > now || isUncertain)
      ) {
        proposals.set(raw.token, { ...raw, state: isUncertain ? "uncertain" : "proposed" });
      }
    }
  } catch {
    // Corrupted/unreadable store: start empty rather than crash the BFF.
  }
}

function pruneExpired(): void {
  const now = Date.now();
  let changed = false;
  for (const [token, proposal] of proposals) {
    // Never prune an uncertain intent (C2): expiring it silently would let a
    // re-propose mint a fresh key and double the economic order. Uncertain
    // entries leave only via an accepted/rejected reconciliation outcome.
    if (proposal.state !== "uncertain" && proposal.expiresAtMs <= now) {
      proposals.delete(token);
      changed = true;
    }
  }
  if (changed) persistProposals();
}

export function registerOrderProposal(input: {
  token: string;
  proposalId?: string;
  kind: "bracket" | "plain";
  dto: CoreBracketDto | CorePlainDto;
  source: "intraday" | "chat";
  refId?: string;
  expiresAtMs: number;
}): StoredOrderProposal {
  loadProposalsFromFile();
  pruneExpired();
  const stored: StoredOrderProposal = {
    token: input.token,
    proposalId: input.proposalId,
    idempotencyKey: crypto.randomUUID(),
    kind: input.kind,
    dto: input.dto,
    source: input.source,
    refId: input.refId,
    expiresAtMs: input.expiresAtMs,
    state: "proposed",
  };
  proposals.set(stored.token, stored);
  persistProposals();
  return stored;
}

export function getStoredOrderProposal(token: string): StoredOrderProposal | null {
  loadProposalsFromFile();
  const proposal = proposals.get(token);
  if (!proposal) return null;
  if (proposal.state !== "uncertain" && proposal.expiresAtMs <= Date.now()) {
    proposals.delete(token);
    persistProposals();
    return null;
  }
  return proposal;
}

/** Lookup by confirmation token OR proposal id (chat pending reads). */
export function findStoredOrderProposal(tokenOrId: string): StoredOrderProposal | null {
  loadProposalsFromFile();
  pruneExpired();
  const byToken = proposals.get(tokenOrId);
  if (byToken) return byToken;
  for (const proposal of proposals.values()) {
    if (proposal.proposalId === tokenOrId) return proposal;
  }
  return null;
}

/** All live (unexpired) proposals. Used to block replacement intents (Inc2a). */
export function listStoredOrderProposals(): StoredOrderProposal[] {
  loadProposalsFromFile();
  pruneExpired();
  return [...proposals.values()];
}

/** Remove the proposal (terminal accept/reject only). No-op when unknown. */
export function deleteStoredOrderProposal(token: string): void {
  if (proposals.delete(token)) persistProposals();
}

/**
 * Peek without consuming: the confirm path reads the intent, submits, and
 * only then deletes (accepted/rejected) or marks it uncertain. Kept under
 * the historical name so existing imports keep working; unlike the old
 * consume-before-submit it never deletes.
 */
export function consumeOrderProposal(token: string): StoredOrderProposal | null {
  return getStoredOrderProposal(token);
}

/** Mark an in-flight intent uncertain so it blocks replacement until reconciled. */
export function markOrderProposalUncertain(token: string): StoredOrderProposal | null {
  const proposal = getStoredOrderProposal(token);
  if (!proposal) return null;
  if (proposal.state !== "uncertain") {
    proposal.state = "uncertain";
    persistProposals();
  }
  return proposal;
}

export function resetOrderProposalsForTests(): void {
  proposals.clear();
  fileLoaded = false;
  // Deliberately do not delete the backing file: a simulated restart clears
  // memory only, and the next access reloads from ORDER_PROPOSAL_PATH.
}

export async function submitOrderProposal(proposal: StoredOrderProposal): Promise<CoreBracketResult> {
  if (proposal.kind === "bracket") {
    return coreSubmitBracket(proposal.dto as CoreBracketDto, proposal.idempotencyKey);
  }
  return coreSubmitOrder(proposal.dto as CorePlainDto, proposal.idempotencyKey);
}

export type ConfirmOrderProposalResult =
  | { ok: true; proposal: StoredOrderProposal; orderId: string; status: string }
  | { ok: false; status: number; detail: string; state: "rejected" | "uncertain"; idempotencyKey: string };

/**
 * Shared confirm: submit under the intent key minted at propose. Accepted
 * and explicitly rejected outcomes delete the proposal; an uncertain outcome
 * (timeout/transport/no-id) keeps it marked `uncertain` so the retry
 * reconciles with core under the same key instead of placing a second order.
 */
export async function confirmOrderProposal(token: string): Promise<ConfirmOrderProposalResult> {
  const proposal = getStoredOrderProposal(token);
  if (!proposal) {
    return { ok: false, status: 403, detail: "Unknown or expired confirmation token.", state: "rejected", idempotencyKey: "" };
  }
  const result = await submitOrderProposal(proposal);
  if (!result.ok) {
    if (result.outcome === "uncertain") {
      markOrderProposalUncertain(token);
      return {
        ok: false,
        status: 202,
        detail: `${result.detail} Re-confirm with the same token to reconcile against core under the original intent; do not propose a replacement order.`,
        state: "uncertain",
        idempotencyKey: proposal.idempotencyKey,
      };
    }
    deleteStoredOrderProposal(token);
    return { ok: false, status: result.status, detail: result.detail, state: "rejected", idempotencyKey: proposal.idempotencyKey };
  }
  deleteStoredOrderProposal(token);
  return { ok: true, proposal, orderId: result.orderId, status: result.status };
}

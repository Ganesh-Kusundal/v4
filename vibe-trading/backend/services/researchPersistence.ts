import { labJobs, researchArtifacts, scheduledRuns } from "./state.ts";
import { entityPersistence, type EntityRow } from "./entityPersistence.ts";

/**
 * Research-state persistence (spec 0007 P3): artifact revisions, lab jobs
 * and scheduled runs live in core entities; the state.ts arrays/Map are the
 * cache. Artifact revisions are immutable documents keyed by revision_id.
 */

type ArtifactRecord = (typeof researchArtifacts)[number];
type ScheduledRecord = Record<string, unknown>;

function upsertArtifact(data: Record<string, unknown>): void {
  const incoming = data as unknown as ArtifactRecord;
  if (!incoming || typeof incoming.revision_id !== "string") return;
  const idx = researchArtifacts.findIndex((a) => a.revision_id === incoming.revision_id);
  if (idx >= 0) researchArtifacts[idx] = incoming;
  else researchArtifacts.push(incoming);
}

function sortArtifacts(): void {
  researchArtifacts.sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
}

export function persistResearchArtifact(rev: ArtifactRecord): void {
  entityPersistence.enqueuePut("research_artifact", rev.revision_id, rev as unknown as Record<string, unknown>, (_kind, _id, remote) => {
    if (remote) upsertArtifact(remote.data);
  });
}

export function persistLabJob(job: Record<string, unknown>): void {
  const id = String(job.id ?? "");
  if (!id) return;
  entityPersistence.enqueuePut("lab_job", id, job, (_kind, entityId, remote) => {
    if (remote) labJobs.set(entityId, remote.data);
  });
}

function upsertScheduled(data: Record<string, unknown>, front = false): void {
  const id = String(data.id ?? "");
  if (!id) return;
  const idx = scheduledRuns.findIndex((r) => r.id === id);
  if (idx >= 0) scheduledRuns[idx] = data as ScheduledRecord;
  else if (front) scheduledRuns.unshift(data as ScheduledRecord);
  else scheduledRuns.push(data as ScheduledRecord);
}

export function persistScheduledRun(item: Record<string, unknown>): void {
  const id = String(item.id ?? "");
  if (!id) return;
  entityPersistence.enqueuePut("scheduled_run", id, item, (_kind, _id, remote) => {
    if (remote) upsertScheduled(remote.data);
  });
}

export function persistScheduledRunDelete(id: string): void {
  entityPersistence.enqueueDelete("scheduled_run", id);
}

function createdAtSeconds(row: EntityRow): number {
  const v = row.data.created_at;
  return typeof v === "number" ? v : 0;
}

/** Hydrate artifacts, lab jobs and scheduled runs from core. Returns rows loaded. */
export async function hydrateResearchFromCore(): Promise<number> {
  let loaded = 0;

  const artifacts = await entityPersistence.hydrate("research_artifact");
  if (artifacts) {
    for (const row of artifacts) upsertArtifact(row.data);
    sortArtifacts();
    loaded += artifacts.length;
  }

  const jobs = await entityPersistence.hydrate("lab_job");
  if (jobs) {
    for (const row of jobs) labJobs.set(row.entity_id, row.data);
    loaded += jobs.length;
  }

  const runs = await entityPersistence.hydrate("scheduled_run");
  if (runs) {
    const coreItems = [...runs].sort((a, b) => createdAtSeconds(b) - createdAtSeconds(a));
    const coreIds = new Set(coreItems.map((r) => r.entity_id));
    const localOnly = scheduledRuns.filter((r) => !coreIds.has(String(r.id)));
    scheduledRuns.length = 0;
    scheduledRuns.push(...coreItems.map((r) => r.data as ScheduledRecord), ...localOnly);
    loaded += runs.length;
  }

  return loaded;
}

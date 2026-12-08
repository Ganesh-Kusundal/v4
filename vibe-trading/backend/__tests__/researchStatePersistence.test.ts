import assert from "node:assert/strict";
import type { Server } from "node:http";
import { afterEach, test } from "node:test";
import express from "express";
import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import { __resetEntityPersistenceForTest } from "../services/entityPersistence.ts";
import { labJobs, researchArtifacts, scheduledRuns } from "../services/state.ts";
import {
  hydrateResearchFromCore,
  persistLabJob,
  persistResearchArtifact,
  persistScheduledRun,
} from "../services/researchPersistence.ts";

// Spec 0007 P3 Task 4: artifact revisions, lab jobs and scheduled runs
// persist in core and rehydrate after a restart, in order.

const realFetch = globalThis.fetch;
const seededArtifactIds = new Set(researchArtifacts.map((a) => a.revision_id));
const seededScheduledIds = new Set(scheduledRuns.map((r) => String(r.id)));

interface StoredEntity {
  data: Record<string, unknown>;
  revision: number;
}
const store = new Map<string, StoredEntity>();

function installCoreMock() {
  process.env.CORE_API_URL = "http://core.test";
  store.clear();
  __resetEntityPersistenceForTest();
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    const match = u.match(/\/api\/agent\/entities\/([^/]+)(?:\/([^/?]+))?/);
    if (!match) return json({}, 404);
    const [, kind, entityId] = match;
    const keyOf = (id: string) => `${kind}:${id}`;
    if (!entityId && (init?.method ?? "GET") === "GET") {
      return json(
        [...store.entries()]
          .filter(([k]) => k.startsWith(`${kind}:`))
          .map(([k, e]) => ({ kind, entity_id: k.slice(kind.length + 1), data: e.data, revision: e.revision })),
      );
    }
    if (!entityId) return json({}, 404);
    const key = keyOf(entityId);
    if ((init?.method ?? "GET") === "PUT") {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        data: Record<string, unknown>;
        revision: number | null;
      };
      const existing = store.get(key);
      if ((existing && body.revision !== existing.revision) || (!existing && body.revision !== null)) {
        return json({ detail: { stored_revision: existing?.revision ?? 0 } }, 409);
      }
      const revision = (existing?.revision ?? 0) + 1;
      store.set(key, { data: body.data, revision });
      return json({ kind, entity_id: entityId, revision });
    }
    if ((init?.method ?? "GET") === "DELETE") {
      store.delete(key);
      return new Response(null, { status: 204 });
    }
    const existing = store.get(key);
    if (!existing) return json({ detail: "no entity" }, 404);
    return json({ kind, entity_id: entityId, data: existing.data, revision: existing.revision });
  }) as typeof fetch;
}

async function waitFor(predicate: () => boolean, label: string): Promise<void> {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 5));
  }
  throw new Error(`Timed out waiting for: ${label}`);
}

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  __resetEntityPersistenceForTest();
  for (let i = researchArtifacts.length - 1; i >= 0; i--) {
    if (!seededArtifactIds.has(researchArtifacts[i].revision_id)) researchArtifacts.splice(i, 1);
  }
  for (let i = scheduledRuns.length - 1; i >= 0; i--) {
    if (!seededScheduledIds.has(String(scheduledRuns[i].id))) scheduledRuns.splice(i, 1);
  }
  labJobs.clear();
});

test("artifact revisions, lab jobs and scheduled runs survive rehydration in order", async () => {
  installCoreMock();
  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter());
  const server: Server = app.listen(0);
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  try {
    // Artifact revision via the real route.
    const art = await realFetch(`${base}/api/research-artifacts`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ artifact_id: "art_p3", subject: "P3 thesis", content: "body" }),
    });
    assert.equal(art.status, 200);
    const { revision } = (await art.json()) as { revision: { revision_id: string } };
    await waitFor(() => store.has(`research_artifact:${revision.revision_id}`), "artifact persisted");

    // Lab job via the real route, then a status transition persisted directly.
    const jobRes = await realFetch(`${base}/api/research-lab/jobs`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ action: "cost_sensitivity", request: { codes: ["TCS"] } }),
    });
    assert.equal(jobRes.status, 200);
    const job = (await jobRes.json()) as { id: string; status: string };
    await waitFor(() => store.has(`lab_job:${job.id}`), "lab job persisted");
    labJobs.get(job.id)!.status = "failed";
    persistLabJob(labJobs.get(job.id)!);
    await waitFor(
      () => (store.get(`lab_job:${job.id}`)?.data.status as string) === "failed",
      "lab job transition persisted",
    );

    // Scheduled runs with distinct created_at for deterministic ordering.
    const older = { id: "sched_p3_old", title: "Old", created_at: 100, status: "pending" };
    const newer = { id: "sched_p3_new", title: "New", created_at: 200, status: "pending" };
    scheduledRuns.push(older as never, newer as never);
    persistScheduledRun(older);
    persistScheduledRun(newer);
    await waitFor(() => store.has("scheduled_run:sched_p3_new"), "scheduled runs persisted");

    // Simulate restart: drop the new records from memory only.
    const artIdx = researchArtifacts.findIndex((a) => a.revision_id === revision.revision_id);
    researchArtifacts.splice(artIdx, 1);
    labJobs.delete(job.id);
    for (let i = scheduledRuns.length - 1; i >= 0; i--) {
      const id = String(scheduledRuns[i].id);
      if (id === "sched_p3_old" || id === "sched_p3_new") scheduledRuns.splice(i, 1);
    }

    assert.ok((await hydrateResearchFromCore()) >= 4);
    assert.ok(researchArtifacts.some((a) => a.revision_id === revision.revision_id));
    assert.equal(labJobs.get(job.id)?.status, "failed");
    const ids = scheduledRuns.map((r) => String(r.id));
    assert.ok(ids.indexOf("sched_p3_new") < ids.indexOf("sched_p3_old"), `order: ${ids.join(",")}`);
  } finally {
    server.close();
  }
});

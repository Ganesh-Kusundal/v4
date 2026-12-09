import assert from "node:assert/strict";
import crypto from "node:crypto";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";

// The Research Lab jobs, the scheduled-research proposal endpoints and the
// seeded demo rows (scheduled run with a fabricated verdict, two seeded
// artifact theses) used to present canned data as real analysis. Honest
// absence / real computation replaces them: lab routes 404, stores start
// empty, artifact compare/export compute real diffs, and next_run_at is
// derived from the stored schedule.

const realFetch = globalThis.fetch;
let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
});

function postJson(path: string, body: Record<string, unknown>) {
  return fetch(`${base}${path}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

test("stores start empty: no seeded scheduled verdict or artifact theses", async () => {
  const runs = (await (await fetch(`${base}/scheduled-runs`)).json()) as Array<Record<string, unknown>>;
  assert.deepEqual(runs, []);
  const artifacts = (await (await fetch(`${base}/api/research-artifacts`)).json()) as {
    count: number;
  };
  assert.equal(artifacts.count, 0);
});

const REMOVED: Array<{ method: string; path: string; body?: Record<string, unknown> }> = [
  { method: "GET", path: "/api/research-lab/catalog" },
  { method: "POST", path: "/api/research-lab/jobs", body: { action: "walk_forward", request: {} } },
  { method: "GET", path: "/api/research-lab/jobs/lab_x" },
  { method: "GET", path: "/api/research-lab/jobs/lab_x/report" },
  { method: "POST", path: "/scheduled-runs/proposals/prop_x/commit", body: {} },
  { method: "POST", path: "/scheduled-runs/proposals/prop_x/discard", body: {} },
];

for (const { method, path, body } of REMOVED) {
  test(`${method} ${path} returns 404 (surface removed, not fabricated)`, async () => {
    const res = await fetch(`${base}${path}`, {
      method,
      headers: body ? { "content-type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    assert.equal(res.status, 404);
  });
}

function istWallParts(epochMs: number) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Kolkata",
    hourCycle: "h23",
    hour: "2-digit",
    minute: "2-digit",
  }).formatToParts(new Date(epochMs));
  const get = (t: string) => parts.find((p) => p.type === t)?.value;
  return { hour: get("hour"), minute: get("minute") };
}

test("POST /scheduled-runs computes a real next_run_at from the cron + timezone", async () => {
  const beforeMs = Date.now();
  const res = await postJson("/scheduled-runs", {
    prompt: "daily brief",
    title: "Daily",
    schedule: "0 8 * * *",
    timezone: "Asia/Kolkata",
  });
  assert.equal(res.status, 200);
  const run = (await res.json()) as Record<string, unknown>;
  const next = run.next_run_at as number;
  assert.equal(typeof next, "number");
  assert.ok(next > beforeMs && next <= beforeMs + 24 * 3600_000, `next ${next} within a day`);
  assert.deepEqual(istWallParts(next), { hour: "08", minute: "00" });
  assert.equal(run.last_verdict, null);
});

test("POST /scheduled-runs with an interval schedule fires one interval from creation", async () => {
  const beforeMs = Date.now();
  const res = await postJson("/scheduled-runs", {
    prompt: "fast",
    schedule: "60000",
    timezone: "UTC",
  });
  assert.equal(res.status, 200);
  const run = (await res.json()) as Record<string, unknown>;
  const next = run.next_run_at as number;
  assert.ok(next >= beforeMs + 60_000 && next <= Date.now() + 60_000, `next ${next}`);
});

test("POST /scheduled-runs with an unparseable schedule reports next_run_at null, not a guess", async () => {
  const res = await postJson("/scheduled-runs", {
    prompt: "mystery",
    schedule: "whenever",
    timezone: "UTC",
  });
  assert.equal(res.status, 200);
  const run = (await res.json()) as Record<string, unknown>;
  assert.equal(run.next_run_at, null);
});

test("PATCH /scheduled-runs recomputes next_run_at when the schedule changes", async () => {
  const created = (await (
    await postJson("/scheduled-runs", { prompt: "p", schedule: "60000", timezone: "UTC" })
  ).json()) as { id: string };
  const res = await fetch(`${base}/scheduled-runs/${created.id}`, {
    method: "PATCH",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ schedule: "0 8 * * *", timezone: "Asia/Kolkata" }),
  });
  assert.equal(res.status, 200);
  const run = (await res.json()) as Record<string, unknown>;
  assert.deepEqual(istWallParts(run.next_run_at as number), { hour: "08", minute: "00" });
});

async function createRevision(body: Record<string, unknown>) {
  const res = await postJson("/api/research-artifacts", body);
  assert.equal(res.status, 200);
  return ((await res.json()) as { revision: Record<string, unknown> }).revision;
}

test("artifact POST defaults are honest (unverified, evidence_missing derived)", async () => {
  const rev = await createRevision({
    artifact_id: "art_honesty",
    subject: "Honesty probe",
    content: "alpha line\nold conclusion\nomega line",
  });
  assert.equal(rev.verification_status, "unverified");
  assert.equal(rev.completeness, "unknown");
  assert.equal(rev.evidence_missing, true);
});

test("artifact compare 404s for unknown or cross-artifact revisions instead of falling back", async () => {
  const a = await createRevision({ artifact_id: "art_cmp", content: "v1" });
  const res = await fetch(
    `${base}/api/research-artifacts/art_cmp/compare?from_revision_id=${a.revision_id}&to_revision_id=ghost`,
  );
  assert.equal(res.status, 404);
  const cross = await fetch(
    `${base}/api/research-artifacts/art_other/compare?from_revision_id=${a.revision_id}&to_revision_id=${a.revision_id}`,
  );
  assert.equal(cross.status, 404);
});

test("artifact compare computes a real line/evidence/metadata diff", async () => {
  const from = await createRevision({
    artifact_id: "art_diff",
    content: "alpha line\nold conclusion\nomega line",
    evidence: [{ source_uri: "kept" }, { source_uri: "dropped" }],
    verification_status: "unverified",
  });
  const to = await createRevision({
    artifact_id: "art_diff",
    content: "alpha line\nnew conclusion\nomega line",
    evidence: [{ source_uri: "kept" }, { source_uri: "added" }],
    verification_status: "verified",
  });
  const res = await fetch(
    `${base}/api/research-artifacts/art_diff/compare?from_revision_id=${from.revision_id}&to_revision_id=${to.revision_id}`,
  );
  assert.equal(res.status, 200);
  const { comparison } = (await res.json()) as {
    comparison: {
      content: { changed: boolean; diff: string[]; truncated: boolean };
      evidence: {
        added: Array<Record<string, unknown>>;
        removed: Array<Record<string, unknown>>;
        unchanged_count: number;
        changed: boolean;
      };
      metadata: Record<string, { from: unknown; to: unknown }>;
    };
  };
  assert.equal(comparison.content.changed, true);
  assert.equal(comparison.content.truncated, false);
  assert.ok(comparison.content.diff.includes("-old conclusion"), comparison.content.diff.join("\n"));
  assert.ok(comparison.content.diff.includes("+new conclusion"), comparison.content.diff.join("\n"));
  assert.ok(comparison.content.diff.includes(" alpha line"), comparison.content.diff.join("\n"));
  assert.deepEqual(comparison.evidence.added, [{ source_uri: "added" }]);
  assert.deepEqual(comparison.evidence.removed, [{ source_uri: "dropped" }]);
  assert.equal(comparison.evidence.unchanged_count, 1);
  assert.equal(comparison.evidence.changed, true);
  assert.deepEqual(comparison.metadata.verification_status, { from: "unverified", to: "verified" });
});

test("artifact comparison export returns the computed comparison with a matching sha256", async () => {
  const from = await createRevision({ artifact_id: "art_exp", content: "one\ntwo" });
  const to = await createRevision({ artifact_id: "art_exp", content: "one\n2" });
  const res = await fetch(
    `${base}/api/research-artifacts/art_exp/export?format=markdown&from_revision_id=${from.revision_id}&to_revision_id=${to.revision_id}`,
  );
  assert.equal(res.status, 200);
  const body = (await res.json()) as { filename: string; content: string; sha256: string };
  assert.match(body.filename, /comparison\.md$/);
  assert.ok(body.content.includes("-two") && body.content.includes("+2"), body.content);
  assert.equal(body.sha256, crypto.createHash("sha256").update(body.content).digest("hex"));

  const bad = await fetch(
    `${base}/api/research-artifacts/art_exp/export?format=json&from_revision_id=${from.revision_id}&to_revision_id=ghost`,
  );
  assert.equal(bad.status, 404);
});

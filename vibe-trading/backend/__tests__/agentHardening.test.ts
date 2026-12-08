import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, test } from "node:test";
import { readUploadedFile, saveUploadedFile } from "../services/uploadStore.ts";
import { __resetEntityPersistenceForTest } from "../services/entityPersistence.ts";
import { llmUsageState, recordLlmTurn, recordLlmUsage } from "../services/state.ts";
import { hydrateSettingsFromCore, persistUsageCounters } from "../services/settingsPersistence.ts";

// Spec 0007 P4: upload reads stay confined to the upload directory,
// including through symlinks planted inside it.

const tempDirs: string[] = [];

afterEach(() => {
  delete process.env.UPLOAD_DIR;
  delete process.env.CORE_API_URL;
  __resetEntityPersistenceForTest();
  llmUsageState.turns = 0;
  llmUsageState.input_tokens = 0;
  llmUsageState.output_tokens = 0;
  llmUsageState.updated_at = null;
  for (const dir of tempDirs.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
});

test("a symlink inside the upload dir cannot escape it", () => {
  const uploadDir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-upload-in-"));
  const outsideDir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-upload-out-"));
  tempDirs.push(uploadDir, outsideDir);
  process.env.UPLOAD_DIR = uploadDir;

  const secretPath = path.join(outsideDir, "secret.txt");
  fs.writeFileSync(secretPath, "SECRET-OUTSIDE", "utf-8");
  fs.symlinkSync(secretPath, path.join(uploadDir, "link_secret.txt"));

  const escaped = readUploadedFile("link_secret.txt") as Record<string, unknown>;
  assert.equal(escaped.ok, false, "symlink escape must be refused");
  assert.ok(!JSON.stringify(escaped).includes("SECRET-OUTSIDE"));

  const legit = saveUploadedFile(Buffer.from("a,b\n1,2\n", "utf8"), "prices.csv", "text/csv");
  const read = readUploadedFile(legit.file_path) as Record<string, unknown>;
  assert.equal(read.ok, true);
  assert.equal(read.row_count, 1);
});

test("traversal and absolute paths are refused", () => {
  const uploadDir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-upload-in-"));
  const outsideDir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-upload-out-"));
  tempDirs.push(uploadDir, outsideDir);
  process.env.UPLOAD_DIR = uploadDir;
  const secretPath = path.join(outsideDir, "secret.txt");
  fs.writeFileSync(secretPath, "SECRET-OUTSIDE", "utf-8");

  for (const probe of ["../secret.txt", "..\\secret.txt", secretPath, "uploads/../secret.txt"]) {
    const read = readUploadedFile(probe) as Record<string, unknown>;
    assert.equal(read.ok, false, `${probe} must be refused`);
    assert.ok(!JSON.stringify(read).includes("SECRET-OUTSIDE"));
  }
});

test("LLM usage counters persist with settings and rehydrate", async () => {
  const realFetchInner = globalThis.fetch;
  const store = new Map<string, { data: Record<string, unknown>; revision: number }>();
  process.env.CORE_API_URL = "http://core.test";
  __resetEntityPersistenceForTest();
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    const match = u.match(/\/api\/agent\/entities\/settings(?:\/([^/?]+))?/);
    if (!match) return json({}, 404);
    const entityId = match[1];
    if (!entityId && (init?.method ?? "GET") === "GET") {
      return json(
        [...store.entries()].map(([id, e]) => ({
          kind: "settings",
          entity_id: id,
          data: e.data,
          revision: e.revision,
        })),
      );
    }
    if (!entityId) return json({}, 404);
    if ((init?.method ?? "GET") === "PUT") {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        data: Record<string, unknown>;
        revision: number | null;
      };
      const existing = store.get(entityId);
      if ((existing && body.revision !== existing.revision) || (!existing && body.revision !== null)) {
        return json({ detail: { stored_revision: existing?.revision ?? 0 } }, 409);
      }
      const revision = (existing?.revision ?? 0) + 1;
      store.set(entityId, { data: body.data, revision });
      return json({ kind: "settings", entity_id: entityId, revision });
    }
    return json({}, 404);
  }) as typeof fetch;
  try {
    recordLlmTurn();
    recordLlmUsage(100, 40);
    recordLlmUsage(10, 5);
    persistUsageCounters();
    const deadline = Date.now() + 3000;
    while (!store.has("usage") && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 5));
    }
    assert.ok(store.has("usage"), "usage counters persisted");

    llmUsageState.turns = 0;
    llmUsageState.input_tokens = 0;
    llmUsageState.output_tokens = 0;
    llmUsageState.updated_at = null;
    await hydrateSettingsFromCore();
    assert.equal(llmUsageState.turns, 1);
    assert.equal(llmUsageState.input_tokens, 110);
    assert.equal(llmUsageState.output_tokens, 45);
    assert.ok(llmUsageState.updated_at);
  } finally {
    globalThis.fetch = realFetchInner;
  }
});

test("AlphaZoo bench results are honestly marked as catalogue-base, not computed", async () => {
  const { ALPHA_CATALOG, getAlphaJob, startAlphaBenchJob } = await import(
    "../services/alphaZoo.ts"
  );
  const target = ALPHA_CATALOG[0];
  const jobId = startAlphaBenchJob({ alpha_id: target.id });
  const deadline = Date.now() + 5000;
  let job = getAlphaJob("bench", jobId);
  while (job?.status !== "done" && Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 10));
    job = getAlphaJob("bench", jobId);
  }
  assert.equal(job?.status, "done");
  const result = job!.result as {
    source?: string;
    meta?: { fetched_instruments?: number; degraded?: boolean };
    top5_by_ir?: Array<{ source?: string }>;
  };
  assert.equal(result.source, "catalog_base");
  assert.equal(result.meta?.degraded, true);
  assert.equal(result.meta?.fetched_instruments, 0);
  assert.equal(result.top5_by_ir?.[0]?.source, "catalog_base");
});

import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, test } from "node:test";
import {
  buildDemoScenario,
  getServerIntradayState,
  resetServerIntradayStateFromDisk,
  setServerIntradayState,
  syncIntradayStateFromCore,
} from "../services/intradayEdge.ts";

// Dedicated suite for the spec 0006 Task 7 workspace blob sync (owed decision:
// test, not amend). Pins conflict adoption, offline fallback and the local
// disk round-trip; revision chaining and startup adoption live in
// intradayWorkspaceCore.test.ts.

const realFetch = globalThis.fetch;
const LAYOUT_ID = "intraday-edge:desk";

interface StoredBlob {
  data: Record<string, unknown>;
  revision: number;
}

const store = new Map<string, StoredBlob>();

function installCoreMock(opts: { conflictOnPut?: boolean } = {}) {
  process.env.CORE_API_URL = "http://core.test";
  process.env.INTRADAY_CORE_SYNC = "1";
  store.clear();

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = decodeURIComponent(String(input));
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    if (!url.includes("/api/charts/workspace/")) return new Response("{}", { status: 404 });
    const existing = store.get(LAYOUT_ID);
    if ((init?.method ?? "GET") === "PUT") {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        data: Record<string, unknown>;
        revision: number | null;
      };
      if (opts.conflictOnPut || (existing && body.revision !== existing.revision)) {
        return json(
          { detail: { message: "stale revision", stored_revision: existing?.revision ?? 0 } },
          409,
        );
      }
      const revision = (existing?.revision ?? 0) + 1;
      store.set(LAYOUT_ID, { data: body.data, revision });
      return json({ layout_id: LAYOUT_ID, revision, updated_at: new Date().toISOString() });
    }
    if (!existing) return json({ detail: "no workspace" }, 404);
    return json({
      layout_id: LAYOUT_ID,
      data: existing.data,
      revision: existing.revision,
      updated_at: new Date().toISOString(),
    });
  }) as typeof fetch;
}

function freshStateFile(): { dir: string; file: string } {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "intraday-ws-"));
  process.env.INTRADAY_STATE_PATH = path.join(dir, "state.json");
  return { dir, file: process.env.INTRADAY_STATE_PATH };
}

async function waitFor(predicate: () => boolean, label: string): Promise<void> {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 10));
  }
  throw new Error(`Timed out waiting for: ${label}`);
}

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  delete process.env.INTRADAY_CORE_SYNC;
  delete process.env.INTRADAY_STATE_PATH;
});

test("a revision conflict adopts the core copy instead of overwriting it", async () => {
  const { dir } = freshStateFile();
  installCoreMock({ conflictOnPut: true });

  const remote = buildDemoScenario("no_trade");
  remote.activeDemo = "custom";
  remote.tradingDay.date = "2026-12-02";
  store.set(LAYOUT_ID, {
    data: JSON.parse(JSON.stringify(remote)) as Record<string, unknown>,
    revision: 5,
  });

  const local = buildDemoScenario("no_trade");
  local.activeDemo = "custom";
  local.tradingDay.date = "2026-12-03";
  setServerIntradayState(local);

  await waitFor(
    () => getServerIntradayState().tradingDay.date === "2026-12-02",
    "conflict adopted the core copy",
  );
  assert.equal((store.get(LAYOUT_ID)?.data.tradingDay as { date: string }).date, "2026-12-02");

  fs.rmSync(dir, { recursive: true, force: true });
});

test("core unavailable leaves the local file copy standing", async () => {
  const { dir, file } = freshStateFile();
  process.env.CORE_API_URL = "http://core.test";
  process.env.INTRADAY_CORE_SYNC = "1";
  globalThis.fetch = (async () => {
    throw new Error("core down");
  }) as typeof fetch;

  const local = buildDemoScenario("no_trade");
  local.activeDemo = "custom";
  local.tradingDay.date = "2026-12-05";
  setServerIntradayState(local);

  await waitFor(() => fs.existsSync(file), "local file written despite core down");
  const onDisk = JSON.parse(fs.readFileSync(file, "utf-8")) as {
    tradingDay: { date: string };
  };
  assert.equal(onDisk.tradingDay.date, "2026-12-05");

  fs.rmSync(dir, { recursive: true, force: true });
});

test("a Node restart rehydrates the workspace from the local file", async () => {
  const { dir } = freshStateFile();

  const local = buildDemoScenario("no_trade");
  local.activeDemo = "custom";
  local.tradingDay.date = "2026-12-04";
  setServerIntradayState(local);

  resetServerIntradayStateFromDisk();
  assert.equal(getServerIntradayState().tradingDay.date, "2026-12-04");

  fs.rmSync(dir, { recursive: true, force: true });
});

test("startup sync is a no-op when core sync is disabled", async () => {
  const { dir } = freshStateFile();
  let fetchCalls = 0;
  globalThis.fetch = (async () => {
    fetchCalls += 1;
    return new Response("{}");
  }) as typeof fetch;

  await syncIntradayStateFromCore();
  assert.equal(fetchCalls, 0);

  fs.rmSync(dir, { recursive: true, force: true });
});

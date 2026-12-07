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

const realFetch = globalThis.fetch;

interface StoredBlob {
  data: Record<string, unknown>;
  revision: number;
}

const store = new Map<string, StoredBlob>();
const putBodies: Array<{ revision: number | null }> = [];

function installCoreMock() {
  process.env.CORE_API_URL = "http://core.test";
  process.env.INTRADAY_CORE_SYNC = "1";
  store.clear();
  putBodies.length = 0;

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    const json = (b: unknown, status = 200) =>
      new Response(JSON.stringify(b), { status, headers: { "content-type": "application/json" } });

    if (u.includes("/api/charts/workspace/")) {
      const layoutId = u.split("/api/charts/workspace/")[1].split("?")[0];
      if ((init?.method ?? "GET") === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          data: Record<string, unknown>;
          revision: number | null;
        };
        putBodies.push({ revision: body.revision });
        const existing = store.get(layoutId);
        if (existing && body.revision !== existing.revision) {
          return json({ detail: { message: "stale revision", stored_revision: existing.revision } }, 409);
        }
        const revision = (existing?.revision ?? 0) + 1;
        store.set(layoutId, { data: body.data, revision });
        return json({ layout_id: layoutId, revision, updated_at: new Date().toISOString() });
      }
      const existing = store.get(layoutId);
      if (!existing) return json({ detail: "no workspace" }, 404);
      return json({
        layout_id: layoutId,
        data: existing.data,
        revision: existing.revision,
        updated_at: new Date().toISOString(),
      });
    }
    return new Response("{}", { status: 404 });
  }) as typeof fetch;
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

test("workspace persists mirror to core blob with revision chaining", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "intraday-core-"));
  process.env.INTRADAY_STATE_PATH = path.join(tmpDir, "state.json");
  installCoreMock();

  const custom = buildDemoScenario("no_trade");
  custom.activeDemo = "custom";
  custom.tradingDay.date = "2026-12-03";
  setServerIntradayState(custom);

  await waitFor(() => store.size === 1, "core blob created");
  const [blob] = [...store.values()];
  assert.equal((blob.data.tradingDay as { date: string }).date, "2026-12-03");
  assert.equal(putBodies[0]?.revision, null);

  const again = buildDemoScenario("no_trade");
  again.activeDemo = "custom";
  again.tradingDay.date = "2026-12-04";
  setServerIntradayState(again);

  await waitFor(() => (store.values().next().value?.revision ?? 0) >= 2, "core revision 2");
  assert.equal(putBodies[1]?.revision, 1);

  fs.rmSync(tmpDir, { recursive: true, force: true });
});

test("startup sync adopts the core blob when it is the stored truth", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "intraday-core-"));
  process.env.INTRADAY_STATE_PATH = path.join(tmpDir, "state.json");
  installCoreMock();

  const remote = buildDemoScenario("no_trade");
  remote.activeDemo = "custom";
  remote.tradingDay.date = "2026-12-02";
  store.set("intraday-edge:desk", {
    data: JSON.parse(JSON.stringify(remote)) as Record<string, unknown>,
    revision: 5,
  });

  resetServerIntradayStateFromDisk();
  assert.notEqual(getServerIntradayState().tradingDay.date, "2026-12-02");

  await syncIntradayStateFromCore();

  assert.equal(getServerIntradayState().tradingDay.date, "2026-12-02");
  assert.equal(getServerIntradayState().activeDemo, "custom");

  fs.rmSync(tmpDir, { recursive: true, force: true });
});

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  delete process.env.CORE_SERVICE_TOKEN;
});

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

test("coreIntradayBars maps epoch-second bars to IST ISO without collapsing by day", async () => {
  process.env.CORE_API_URL = "http://core.test";
  const seenUrls: string[] = [];
  // 2026-12-04 09:15 IST and 09:30 IST in epoch seconds.
  const t0915 = Math.floor(Date.UTC(2026, 11, 4, 3, 45, 0) / 1000);
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    seenUrls.push(u);
    return jsonRes({
      symbol: "TCS",
      exchange: "NSE",
      interval: "15m",
      source: "datalake",
      bars: [
        { time: t0915, open: 100, high: 110, low: 90, close: 100, volume: 1000 },
        { time: t0915 + 900, open: 100, high: 120, low: 95, close: 115, volume: 2000 },
      ],
    });
  }) as typeof fetch;

  const { coreIntradayBars } = await import("../services/coreClient.ts");
  const got = await coreIntradayBars("NSE:TCS", "15m", "2026-12-04T09:15:00", "2026-12-04T15:30:00");

  assert.ok(got, "core bars expected");
  assert.deepEqual(
    got.bars.map((b) => b.time),
    ["2026-12-04T09:15:00", "2026-12-04T09:30:00"],
  );
  assert.equal(got.bars[1].close, 115);
  assert.ok(seenUrls[0].includes("/api/charts/history/NSE:TCS"), seenUrls[0]);
  assert.ok(seenUrls[0].includes("interval=15m"), seenUrls[0]);
});

test("coreWorkspaceGet/Put round-trip revision and map 409 conflicts", async () => {
  process.env.CORE_API_URL = "http://core.test";
  let stored: { data: Record<string, unknown>; revision: number } | null = null;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (init?.method === "PUT") {
      const body = JSON.parse(String(init.body)) as { data: Record<string, unknown>; revision: number | null };
      if (stored && body.revision !== stored.revision) {
        return jsonRes({ detail: { stored_revision: stored.revision } }, 409);
      }
      stored = { data: body.data, revision: (stored?.revision ?? 0) + 1 };
      return jsonRes({ revision: stored.revision });
    }
    if (!stored) return jsonRes({ detail: "missing" }, 404);
    return jsonRes({ data: stored.data, revision: stored.revision, updated_at: "2026-12-04T10:00:00Z" });
  }) as typeof fetch;

  const { coreWorkspaceGet, coreWorkspacePut } = await import("../services/coreClient.ts");

  assert.equal(await coreWorkspaceGet("intraday-edge:desk"), null, "404 maps to null");
  const put = await coreWorkspacePut("intraday-edge:desk", { probe: 1 }, null);
  assert.deepEqual(put, { ok: true, revision: 1 });

  const got = await coreWorkspaceGet("intraday-edge:desk");
  assert.deepEqual(got?.data, { probe: 1 });
  assert.equal(got?.revision, 1);

  const conflict = await coreWorkspacePut("intraday-edge:desk", { probe: 2 }, 99);
  assert.deepEqual(conflict, { ok: false, conflict: true, storedRevision: 1 });
});

test("core requests carry the service token as X-API-Key", async () => {
  process.env.CORE_API_URL = "http://core.test";
  process.env.CORE_SERVICE_TOKEN = "service-secret";
  let seenHeaders: Record<string, string> | undefined;
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    seenHeaders = init?.headers as Record<string, string>;
    return jsonRes({ layout_id: "intraday-edge:desk", data: { probe: 1 }, revision: 1 });
  }) as typeof fetch;

  const { coreWorkspaceGet } = await import("../services/coreClient.ts");
  await coreWorkspaceGet("intraday-edge:desk");
  assert.equal(seenHeaders?.["x-api-key"], "service-secret");
});

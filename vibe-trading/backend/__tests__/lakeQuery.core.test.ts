import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { queryDatalakeSql } from "../services/duckdbService.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
});

test("queryDatalakeSql prefers the core lake route when CORE_API_URL is set", async () => {
  process.env.CORE_API_URL = "http://core.test";
  const seen: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    seen.push(u);
    assert.ok(u.includes("/api/lake/query"), `unexpected url ${u}`);
    const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
    assert.equal(body["sql"], "SELECT 1 AS x");
    return new Response(
      JSON.stringify({
        ok: true,
        source: "datalake",
        columns: ["x"],
        rows: [[1]],
        row_count: 1,
        truncated: false,
        point_in_time_safe: true,
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
  }) as typeof fetch;

  let runnerCalled = false;
  const result = await queryDatalakeSql(
    { sql: "SELECT 1 AS x", limit: 5 },
    {
      runner: async () => {
        runnerCalled = true;
        return { ok: true, via: "bridge" };
      },
    },
  );

  assert.equal(runnerCalled, false);
  assert.equal(result["ok"], true);
  assert.deepEqual(result["rows"], [[1]]);
  assert.equal(seen.length, 1);
});

test("queryDatalakeSql returns typed unavailable when core is unreachable (bridge retired)", async () => {
  process.env.CORE_API_URL = "http://core.test";
  globalThis.fetch = (async () => {
    throw new Error("ECONNREFUSED");
  }) as typeof fetch;

  let runnerCalled = false;
  const result = await queryDatalakeSql(
    { sql: "SELECT 1 AS x" },
    {
      runner: async () => {
        runnerCalled = true;
        return { ok: true, via: "bridge" };
      },
    },
  );

  assert.equal(runnerCalled, false);
  assert.equal(result["ok"], false);
  assert.equal(result["error"], "lake_unavailable");
  assert.equal(result["via"], "none");
});

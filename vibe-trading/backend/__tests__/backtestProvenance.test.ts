import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { afterEach, test } from "node:test";

import { artifactDigest, runDynamicBacktest } from "../services/backtestData.ts";
import { provenanceFromSourceLabel } from "../../shared/provenance.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  delete process.env.GATEWAY_URL;
});

test("artifactDigest hashes the actual csv bytes", () => {
  const csv = "timestamp,equity,drawdown\n2026-01-01,100000,0\n";
  const d = artifactDigest(csv);
  assert.equal(d.size_bytes, Buffer.byteLength(csv));
  assert.equal(d.sha256, createHash("sha256").update(csv).digest("hex"));
  assert.equal(d.sha256.length, 64);
});

test("provenanceFromSourceLabel maps raw source labels honestly", () => {
  assert.deepEqual(provenanceFromSourceLabel("datalake", "2026-01-01T00:00:00.000Z"), {
    source: "datalake",
    as_of: "2026-01-01T00:00:00.000Z",
  });
  assert.equal(provenanceFromSourceLabel("unavailable").source, "unavailable");
  assert.equal(provenanceFromSourceLabel("local_sim").source, "catalog");
});

test("recorded sqlite-shaped simulate payload passes the contract schema", async () => {
  const { simulatePortfolioResultSchema, gatewayHealthSchema } = await import(
    "../../shared/schemas.ts"
  );
  const ok = simulatePortfolioResultSchema.safeParse({
    equity_curve: [{ time: "2026-01-02", equity: 100500, drawdown: -0.01, extra_field: 1 }],
    daily_rets: [0.001, -0.002],
    final_equity: 100500,
    source_by_symbol: { RELIANCE: "datalake" },
  });
  assert.equal(ok.success, true);
  const health = gatewayHealthSchema.safeParse({
    status: "ok",
    ready: true,
    brokers: [{ name: "dhan", available: true }],
    feed: { broker: "dhan" },
  });
  assert.equal(health.success, true);
});

test("malformed core simulate payload becomes typed unavailable, not NaN metrics", async () => {
  process.env.CORE_API_URL = "http://core.test";
  process.env.GATEWAY_URL = "http://gw.test";
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("/api/lake/simulate-portfolio")) {
      // equity_curve present (passes the old `in` check) but wrong-typed.
      return new Response(
        JSON.stringify({ equity_curve: "not-an-array", daily_rets: [], final_equity: "oops" }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    return new Response(JSON.stringify({ error: "down" }), { status: 503 });
  }) as typeof fetch;

  const run = await runDynamicBacktest({ prompt: "t", codes: ["RELIANCE"], days: 30 });
  assert.equal(run.data.data_status, "unavailable");
  const serialized = JSON.stringify(run.data);
  assert.ok(!serialized.includes("NaN"), "no NaN leaks into the run payload");
  const provenance = run.data.provenance as Array<{ symbol?: string; source: string }>;
  assert.ok(Array.isArray(provenance) && provenance.length > 0);
});

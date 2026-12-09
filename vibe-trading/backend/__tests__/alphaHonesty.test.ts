import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createAlphaRouter } from "../routes/alphaRoutes.ts";

// Alpha bench/compare used to return catalog constants (`base_ic`) plus a
// deterministic jitter, presented as measured alive/dead rankings, and
// readiness claimed every universe ready although the lake is
// NSE-equity-only. Until real IC computation lands (Part D), execution
// routes are absent and readiness says so.

let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createAlphaRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
});

test("readiness never claims a universe the lake cannot serve", async () => {
  const body = (await (await fetch(`${base}/alpha/readiness`)).json()) as {
    universes: Record<string, { ready: boolean; reason: string }>;
    zoo_counts: Record<string, number>;
  };
  for (const u of ["us_sp500", "csi300", "hk_hsi", "crypto_top20"]) {
    assert.equal(body.universes[u]?.ready, false, u);
    assert.equal(body.universes[u]?.reason, "no_lake_coverage", u);
  }
  assert.ok(Object.values(body.zoo_counts).reduce((a, b) => a + b, 0) > 0);
});

test("bench/compare execution is absent, not jittered constants", async () => {
  for (const p of ["/alpha/bench", "/alpha/compare"]) {
    const res = await fetch(`${base}${p}`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: "{}",
    });
    assert.equal(res.status, 404, p);
  }
  for (const p of ["/alpha/bench/job_x", "/alpha/compare/job_x"]) {
    const res = await fetch(`${base}${p}`);
    assert.equal(res.status, 404, p);
  }
});

test("catalog browsing still works", async () => {
  const res = await fetch(`${base}/alpha/list?limit=3`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as { alphas: Array<Record<string, unknown>>; total: number };
  assert.equal(body.alphas.length, 3);
  assert.ok(body.total >= 3);
});

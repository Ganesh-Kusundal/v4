import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createBacktestRouter } from "../routes/backtestRoutes.ts";

// Reports must list runs the user actually created. ensureSeededRuns used
// to inject three demo runs (fixed ids, past dates, invented prompts) into
// every cold start, presented as the user's own history.

let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createBacktestRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
});

test("GET /runs on a fresh router returns no seeded demo runs", async () => {
  const res = await fetch(`${base}/runs`);
  assert.equal(res.status, 200);
  const runs = (await res.json()) as Array<Record<string, unknown>>;
  assert.deepEqual(runs, []);
});

test("seeded demo run ids are not fabricated into existence", async () => {
  for (const id of [
    "run_20261124_nifty_largecap_momentum",
    "run_20261121_banknifty_trend",
    "run_20261118_india_macro_core",
  ]) {
    const res = await fetch(`${base}/runs/${id}`);
    assert.equal(res.status, 404, id);
  }
});

/**
 * `/api/shannon/*` honesty: there is no Gildata/Shannon integration, so the
 * fabricated catalog and diagnosis payloads are gone (404). The status probe
 * stays and answers the truth — not configured.
 */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import type { Server } from "node:http";

import express from "express";

import { createPortfolioRouter } from "../routes/portfolioRoutes.ts";

let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createPortfolioRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
});

test("GET /api/shannon/status reports configured:false — no Shannon backend exists", async () => {
  const res = await fetch(`${base}/api/shannon/status`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as { configured: boolean };
  assert.equal(body.configured, false);
});

test("GET /api/shannon/catalog is gone — 404, not fabricated universes", async () => {
  const res = await fetch(`${base}/api/shannon/catalog`);
  assert.equal(res.status, 404);
});

test("POST /api/shannon/diagnosis is gone — 404, not fabricated risk data", async () => {
  const res = await fetch(`${base}/api/shannon/diagnosis`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ holdings: [{ code: "600000.SH", weight: 1 }] }),
  });
  assert.equal(res.status, 404);
});

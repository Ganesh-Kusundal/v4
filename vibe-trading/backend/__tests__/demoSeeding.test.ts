import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import { createPortfolioRouter } from "../routes/portfolioRoutes.ts";
import { createIntradayRouter } from "../routes/intradayRoutes.ts";

// Paper accounts, the pixel-office board and the intraday desk used to
// start from seeded demo rows presented as the user's own state. They now
// start empty (create flows are real), and the explicitly-loaded intraday
// demo scenario is machine-labeled `demo: true` on its payload.

let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createPortfolioRouter());
  app.use(createWorkspaceRouter());
  app.use(createIntradayRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
});

test("paper accounts start empty — no seeded demo account", async () => {
  const accounts = (await (await fetch(`${base}/api/paper-accounts`)).json()) as unknown[];
  assert.deepEqual(accounts, []);
});

test("pixel office starts empty", async () => {
  const board = (await (await fetch(`${base}/api/pixel-office`)).json()) as {
    agents: unknown[];
    tasks: unknown[];
  };
  assert.deepEqual(board.agents, []);
  assert.deepEqual(board.tasks, []);
});

test("intraday demo payload is machine-labeled demo", async () => {
  const res = await fetch(`${base}/api/intraday/demo`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ mode: "active_banking" }),
  });
  assert.equal(res.status, 200);
  const body = (await res.json()) as { demo?: boolean };
  assert.equal(body.demo, true);

  const demos = (await (await fetch(`${base}/api/intraday/demos`)).json()) as Record<
    string,
    { demo?: boolean }
  >;
  assert.equal(demos.active_banking?.demo, true);
  assert.equal(demos.no_trade?.demo, true);
});

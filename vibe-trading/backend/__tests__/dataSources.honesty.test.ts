import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";

const realFetch = globalThis.fetch;
let server: Server;
let base = "";

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

after(() => {
  server.close();
  globalThis.fetch = realFetch;
});

// No history-job runner, data scanner, or Gildata/Tushare/Baostock adapter
// exists anywhere in this build. Every one of these endpoints used to return
// hardcoded state or fabricate a "completed" job — honest absence means 404.
const REMOVED_ENDPOINTS: Array<{ method: string; path: string; body?: unknown }> = [
  { method: "GET", path: "/data/scans" },
  { method: "POST", path: "/data/scans", body: { codes: ["AAPL"] } },
  { method: "POST", path: "/data/scans/scan_fake/cancel" },
  { method: "GET", path: "/data/capabilities" },
  { method: "GET", path: "/data/history/storage" },
  { method: "PUT", path: "/data/history/storage", body: { quota_bytes: 1, retention_days: 1 } },
  { method: "GET", path: "/data/history/jobs" },
  { method: "GET", path: "/data/history/jobs/hist_fake" },
  { method: "POST", path: "/data/history/plan", body: { codes: ["AAPL"] } },
  { method: "POST", path: "/data/history/jobs", body: { codes: ["AAPL"] } },
  { method: "POST", path: "/data/history/jobs/hist_fake/resume" },
  { method: "POST", path: "/data/history/jobs/hist_fake/cancel" },
  { method: "PUT", path: "/data/history/jobs/hist_fake/pin?pinned=true" },
  { method: "DELETE", path: "/data/history/jobs/hist_fake" },
  { method: "POST", path: "/data/history/prune" },
];

for (const { method, path, body } of REMOVED_ENDPOINTS) {
  test(`${method} ${path} returns 404 (no history/data runner implemented)`, async () => {
    const res = await fetch(`${base}${path}`, {
      method,
      headers: body === undefined ? undefined : { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    assert.equal(res.status, 404);
  });
}

// The whole data-source settings surface was fabricated: GET returned
// hardcoded token flags that could never become true, and PUT only ever
// applied `gildata_features` while ignoring every other field.
const REMOVED_SETTINGS_ENDPOINTS: Array<{ method: string; path: string; body?: unknown }> = [
  { method: "GET", path: "/settings/data-sources" },
  {
    method: "PUT",
    path: "/settings/data-sources",
    body: { gildata_features: ["fin_query"], tushare_token: "x", source_orders: [] },
  },
];

for (const { method, path, body } of REMOVED_SETTINGS_ENDPOINTS) {
  test(`${method} ${path} returns 404 (no data-source adapter implemented)`, async () => {
    const res = await fetch(`${base}${path}`, {
      method,
      headers: body === undefined ? undefined : { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    assert.equal(res.status, 404);
  });
}

import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";

const realFetch = globalThis.fetch;
let server: Server;
let base = "";

// The route under test performs an outbound probe with global fetch; the test
// client also uses fetch to reach the local express server. Intercept only
// non-local requests.
let probeHandler: (url: string, init?: RequestInit) => Promise<Response> = () =>
  Promise.reject(new TypeError("fetch failed"));

globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  if (url.startsWith(base)) return realFetch(input, init);
  return probeHandler(url, init);
}) as typeof fetch;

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

function postTest(body: Record<string, unknown>) {
  return fetch(`${base}/settings/custom-providers/test`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

test("POST /settings/custom-providers/test rejects a missing base_url", async () => {
  const res = await postTest({ model: "m", api_key: "k" });
  assert.equal(res.status, 400);
});

test("POST /settings/custom-providers/test reports failure when the provider is unreachable", async () => {
  probeHandler = () => Promise.reject(new TypeError("fetch failed"));
  const res = await postTest({
    base_url: "https://unreachable.example.com/v1",
    model: "m",
    api_key: "sk-test",
  });
  assert.equal(res.status, 502);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.status, "error");
  assert.equal(body.ok, false);
  assert.equal(typeof body.latency_ms, "number");
  assert.equal(typeof body.error, "string");
});

test("POST /settings/custom-providers/test probes {base_url}/models and returns real response data", async () => {
  let seenUrl = "";
  let seenAuth: string | null = null;
  probeHandler = (url, init) => {
    seenUrl = url;
    seenAuth = new Headers(init?.headers).get("authorization");
    return Promise.resolve(
      new Response(JSON.stringify({ data: [{ id: "glm-5.3-flash" }] }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
  };
  const res = await postTest({
    base_url: "https://provider.example.com/v1/",
    model: "glm-5.3-flash",
    api_key: "sk-secret",
  });
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.status, "ok");
  assert.equal(body.ok, true);
  assert.equal(body.http_status, 200);
  assert.equal(typeof body.test_id, "string");
  assert.equal(typeof body.latency_ms, "number");
  // The preview is the real (truncated) response body — never a canned "OK".
  assert.match(String(body.response_preview), /glm-5\.3-flash/);
  assert.doesNotMatch(String(body.response_preview), /^OK$/);
  // Probe hit the OpenAI-compatible models endpoint with the bearer key.
  assert.equal(seenUrl, "https://provider.example.com/v1/models");
  assert.equal(seenAuth, "Bearer sk-secret");
});

test("POST /settings/custom-providers/test reports a real HTTP failure status", async () => {
  probeHandler = () =>
    Promise.resolve(new Response("unauthorized", { status: 401 }));
  const res = await postTest({
    base_url: "https://provider.example.com/v1",
    model: "m",
    api_key: "bad-key",
  });
  assert.equal(res.status, 502);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.status, "error");
  assert.equal(body.ok, false);
  assert.equal(body.http_status, 401);
});

test("GET /api/system/update honestly reports no update channel", async () => {
  const res = await fetch(`${base}/api/system/update`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.available, false);
  assert.equal(body.current_version, body.latest_version);
});

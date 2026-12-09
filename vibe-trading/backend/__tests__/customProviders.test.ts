import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import {
  clearProviderApiKey,
  customProviders,
  getProviderApiKey,
  llmSettingsState,
} from "../services/state.ts";

const originalLlm = {
  provider: llmSettingsState.provider,
  model_name: llmSettingsState.model_name,
  base_url: llmSettingsState.base_url,
};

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
  customProviders.length = 0;
  llmSettingsState.provider = originalLlm.provider;
  llmSettingsState.model_name = originalLlm.model_name;
  llmSettingsState.base_url = originalLlm.base_url;
  for (const id of ["nokey", "withkey", "openrouter"]) clearProviderApiKey(id);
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

function postJson(path: string, body: Record<string, unknown>) {
  return fetch(`${base}${path}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

test("POST /settings/custom-providers stores the key and reports configured honestly", async () => {
  const noKey = await postJson("/settings/custom-providers", {
    id: "nokey",
    label: "No Key",
    base_url: "https://nokey.example.com/v1",
    model: "nokey-model",
  });
  assert.equal(noKey.status, 200);
  const noKeyBody = (await noKey.json()) as { provider: Record<string, unknown> };
  assert.equal(noKeyBody.provider.api_key_configured, false);

  const withKey = await postJson("/settings/custom-providers", {
    id: "withkey",
    label: "With Key",
    base_url: "https://withkey.example.com/v1",
    model: "withkey-model",
    api_key: "sk-custom-secret-123",
  });
  assert.equal(withKey.status, 200);
  const withKeyText = await withKey.text();
  assert.ok(!withKeyText.includes("sk-custom-secret-123"), "raw key must not be returned");
  assert.equal(JSON.parse(withKeyText).provider.api_key_configured, true);
  assert.equal(getProviderApiKey("withkey"), "sk-custom-secret-123");

  // Re-saving the same id updates instead of duplicating, and a save without
  // a key keeps the previously stored one configured.
  const resave = await postJson("/settings/custom-providers", {
    id: "withkey",
    label: "With Key Renamed",
    base_url: "https://withkey.example.com/v1",
    model: "withkey-model-2",
  });
  assert.equal(resave.status, 200);
  const list = (await (await fetch(`${base}/settings/custom-providers`)).json()) as {
    providers: Array<Record<string, unknown>>;
  };
  assert.equal(list.providers.filter((p) => p.id === "withkey").length, 1);
  const saved = list.providers.find((p) => p.id === "withkey");
  assert.equal(saved?.label, "With Key Renamed");
  assert.equal(saved?.api_key_configured, true);
  assert.equal(list.providers.find((p) => p.id === "nokey")?.api_key_configured, false);
});

test("POST /settings/custom-providers validates field types", async () => {
  const res = await postJson("/settings/custom-providers", { id: 42, api_key: "k" });
  assert.equal(res.status, 400);
});

test("POST /settings/custom-providers/:id/activate 404s for an unknown provider", async () => {
  const res = await postJson("/settings/custom-providers/ghost/activate", { confirm: true });
  assert.equal(res.status, 404);
});

test("activating a custom provider flips active and applies its settings to the LLM state", async () => {
  // Self-contained: create the provider here rather than depending on the
  // save test above having run first.
  const saved = await postJson("/settings/custom-providers", {
    id: "withkey",
    label: "With Key Renamed",
    base_url: "https://withkey.example.com/v1",
    model: "withkey-model-2",
    api_key: "sk-custom-secret-123",
  });
  assert.equal(saved.status, 200);
  await postJson("/settings/custom-providers", {
    id: "nokey",
    label: "No Key",
    base_url: "https://nokey.example.com/v1",
    model: "nokey-model",
  });
  const res = await postJson("/settings/custom-providers/withkey/activate", { confirm: true });
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.active_id, "withkey");
  assert.equal(body.model, "withkey-model-2");
  assert.equal(body.base_url, "https://withkey.example.com/v1");
  assert.equal(llmSettingsState.provider, "openrouter");
  assert.equal(llmSettingsState.model_name, "withkey-model-2");
  assert.equal(llmSettingsState.base_url, "https://withkey.example.com/v1");
  // The stored custom key becomes the openrouter-path key so chat calls use it.
  assert.equal(getProviderApiKey("openrouter"), "sk-custom-secret-123");

  const list = (await (await fetch(`${base}/settings/custom-providers`)).json()) as {
    providers: Array<Record<string, unknown>>;
  };
  assert.equal(list.providers.find((p) => p.id === "withkey")?.active, true);
  assert.equal(list.providers.find((p) => p.id === "nokey")?.active, false);
});

test("POST /settings/custom-providers/test truncates a large probe body to the preview", async () => {
  probeHandler = () => Promise.resolve(new Response("x".repeat(100_000), { status: 200 }));
  const res = await postTest({
    base_url: "https://provider.example.com/v1",
    model: "m",
    api_key: "k",
  });
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(String(body.response_preview).length, 200);
});

test("GET /api/system/update honestly reports no update channel", async () => {
  const res = await fetch(`${base}/api/system/update`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.available, false);
  assert.equal(body.current_version, body.latest_version);
});

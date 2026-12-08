import assert from "node:assert/strict";
import type { Server } from "node:http";
import { afterEach, test } from "node:test";
import express from "express";
import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import { __resetEntityPersistenceForTest, entityPersistence } from "../services/entityPersistence.ts";
import {
  channelState,
  clearProviderApiKey,
  customProviders,
  dataSourceSettingsState,
  getLlmSettingsSnapshot,
  getProviderApiKey,
  llmSettingsState,
} from "../services/state.ts";
import {
  hydrateSettingsFromCore,
  persistChannelSettings,
  persistCustomProviders,
  persistDataSourceSettings,
} from "../services/settingsPersistence.ts";

// Spec 0007 P3 Task 3: settings families persist in core and rehydrate after
// a restart; provider keys are never returned in clear text.

const realFetch = globalThis.fetch;
const savedEnv = {
  openrouter: process.env.OPENROUTER_API_KEY,
  gemini: process.env.GEMINI_API_KEY,
};

interface StoredEntity {
  data: Record<string, unknown>;
  revision: number;
}
const store = new Map<string, StoredEntity>();

function installCoreMock() {
  process.env.CORE_API_URL = "http://core.test";
  store.clear();
  __resetEntityPersistenceForTest();
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = decodeURIComponent(String(input));
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
    const match = u.match(/\/api\/agent\/entities\/settings(?:\/([^/?]+))?/);
    if (!match) return json({}, 404);
    const entityId = match[1];
    if (!entityId && (init?.method ?? "GET") === "GET") {
      return json(
        [...store.entries()].map(([id, e]) => ({
          kind: "settings",
          entity_id: id,
          data: e.data,
          revision: e.revision,
        })),
      );
    }
    if ((init?.method ?? "GET") === "PUT" && entityId) {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        data: Record<string, unknown>;
        revision: number | null;
      };
      const existing = store.get(entityId);
      if ((existing && body.revision !== existing.revision) || (!existing && body.revision !== null)) {
        return json({ detail: { stored_revision: existing?.revision ?? 0 } }, 409);
      }
      const revision = (existing?.revision ?? 0) + 1;
      store.set(entityId, { data: body.data, revision });
      return json({ kind: "settings", entity_id: entityId, revision });
    }
    return json({}, 404);
  }) as typeof fetch;
}

async function waitFor(predicate: () => boolean, label: string): Promise<void> {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 5));
  }
  throw new Error(`Timed out waiting for: ${label}`);
}

function resetSettingsState() {
  llmSettingsState.provider = "openrouter";
  llmSettingsState.model_name = "default-model";
  llmSettingsState.base_url = "https://openrouter.example";
  llmSettingsState.temperature = 0.2;
  llmSettingsState.timeout_seconds = 120;
  llmSettingsState.max_retries = 2;
  llmSettingsState.reasoning_effort = "medium";
  clearProviderApiKey("openrouter");
  clearProviderApiKey("gemini");
}

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.CORE_API_URL;
  __resetEntityPersistenceForTest();
  customProviders.length = 0;
  dataSourceSettingsState.gildata_features = ["fin_query", "market_quotes"];
  channelState.channels.telegram.enabled = false;
  resetSettingsState();
  for (const [k, v] of [
    ["OPENROUTER_API_KEY", savedEnv.openrouter],
    ["GEMINI_API_KEY", savedEnv.gemini],
  ] as const) {
    if (v === undefined) delete process.env[k];
    else process.env[k] = v;
  }
});

test("LLM settings and provider key persist through the route and rehydrate masked", async () => {
  installCoreMock();
  resetSettingsState();
  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter());
  const server: Server = app.listen(0);
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  try {
    const put = await realFetch(`${base}/settings/llm`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        provider: "gemini",
        model_name: "custom-model",
        temperature: 0.7,
        api_key: "sk-test-gemini-123456789",
      }),
    });
    assert.equal(put.status, 200);
    const putBody = await put.text();
    assert.ok(!putBody.includes("sk-test-gemini-123456789"), "raw key must not be returned");

    await waitFor(() => store.has("llm") && store.has("provider_keys"), "settings persisted");
    assert.equal((store.get("llm")?.data.model_name as string), "custom-model");

    // Simulate restart: memory state back to defaults, core is the truth.
    resetSettingsState();
    assert.equal(await hydrateSettingsFromCore(), 2);
    assert.equal(llmSettingsState.provider, "gemini");
    assert.equal(llmSettingsState.model_name, "custom-model");
    assert.equal(llmSettingsState.temperature, 0.7);
    assert.equal(getProviderApiKey("gemini"), "sk-test-gemini-123456789");
    const snapshot = JSON.stringify(getLlmSettingsSnapshot());
    assert.ok(!snapshot.includes("sk-test-gemini-123456789"), "snapshot masks the key");

    const invalid = await realFetch(`${base}/settings/llm`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ temperature: "hot" }),
    });
    assert.equal(invalid.status, 400);
  } finally {
    server.close();
  }
});

test("custom providers, data sources and channels persist and rehydrate", async () => {
  installCoreMock();
  __resetEntityPersistenceForTest();

  customProviders.push({ id: "p1", label: "Mine", base_url: "https://x.example", model: "m1" });
  dataSourceSettingsState.gildata_features = ["fin_query"];
  channelState.channels.telegram.enabled = true;
  persistCustomProviders();
  persistDataSourceSettings();
  persistChannelSettings();
  await waitFor(() => store.size >= 3, "families persisted");

  customProviders.length = 0;
  dataSourceSettingsState.gildata_features = ["market_quotes"];
  channelState.channels.telegram.enabled = false;

  assert.equal(await hydrateSettingsFromCore(), 3);
  assert.equal(customProviders[0]?.id, "p1");
  assert.deepEqual(dataSourceSettingsState.gildata_features, ["fin_query"]);
  assert.equal(channelState.channels.telegram.enabled, true);
  assert.equal(channelState.running, false, "runtime flag is never restored as running");
  await entityPersistence.flush();
});

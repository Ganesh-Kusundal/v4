import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import { fetchGeminiModelIds } from "../services/geminiModels.ts";
import { clearProviderApiKey, setProviderApiKey } from "../services/state.ts";

const realFetch = globalThis.fetch;
let server: Server;
let base = "";
let modelsHandler: () => Promise<Response> = () =>
  Promise.resolve(new Response(JSON.stringify({ models: [] }), { status: 200 }));

// Intercept outbound Google calls; pass local test-client traffic through.
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  if (base && url.startsWith(base)) return realFetch(input, init);
  return modelsHandler();
}) as typeof fetch;

before(() => {
  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter());
  server = app.listen(0);
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  clearProviderApiKey("gemini");
});

after(() => {
  server.close();
  globalThis.fetch = realFetch;
  setProviderApiKey("gemini", process.env.GEMINI_API_KEY ?? "");
});

test("fetchGeminiModelIds strips prefix and filters to generateContent models", async () => {
  modelsHandler = () =>
    Promise.resolve(
      new Response(
        JSON.stringify({
          models: [
            { name: "models/gemini-x", supportedGenerationMethods: ["generateContent"] },
            { name: "models/embed-y", supportedGenerationMethods: ["embedContent"] },
            { name: "models/gemini-z", supportedGenerationMethods: ["generateContent", "countTokens"] },
          ],
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
  assert.deepEqual(await fetchGeminiModelIds("test-key"), ["gemini-x", "gemini-z"]);
});

test("fetchGeminiModelIds throws on provider failure instead of inventing names", async () => {
  modelsHandler = () => Promise.resolve(new Response("boom", { status: 500 }));
  await assert.rejects(() => fetchGeminiModelIds("test-key"), /HTTP 500/);
});

test("POST /settings/llm/models for gemini without a key returns empty + warning, no invented names", async () => {
  clearProviderApiKey("gemini");
  const res = await fetch(`${base}/settings/llm/models`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ provider: "gemini" }),
  });
  assert.equal(res.status, 200);
  const body = (await res.json()) as Record<string, unknown>;
  assert.equal(body.provider, "gemini");
  assert.deepEqual(body.models, []);
  assert.equal(body.warning_code, "api_key_required");
  assert.ok(!JSON.stringify(body).includes("gemini-4-hydrogen"));
});

test("POST /settings/llm/models for gemini with a key returns the real provider list", async () => {
  setProviderApiKey("gemini", "test-gemini-key");
  modelsHandler = () =>
    Promise.resolve(
      new Response(
        JSON.stringify({
          models: [{ name: "models/gemini-real-1", supportedGenerationMethods: ["generateContent"] }],
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
  const res = await fetch(`${base}/settings/llm/models`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ provider: "gemini" }),
  });
  assert.equal(res.status, 200);
  const body = (await res.json()) as { models: string[]; source: string; warning_code: unknown };
  assert.deepEqual(body.models, ["gemini-real-1"]);
  assert.equal(body.source, "provider");
  assert.equal(body.warning_code, null);
});

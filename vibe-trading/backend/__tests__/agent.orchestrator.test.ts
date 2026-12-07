import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, test } from "node:test";

import { runOpenRouterOrchestrator } from "../services/geminiAgent.ts";
import { resetGatewayCache } from "../services/gateway.ts";
import { executeAgentTool, getAgentToolSpecs, getPendingOrderProposal } from "../services/toolRegistry.ts";
import { readUploadedFile, saveUploadedFile } from "../services/uploadStore.ts";

const realFetch = globalThis.fetch;
const tempDirs: string[] = [];

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.UPLOAD_DIR;
  delete process.env.CORE_API_URL;
  for (const dir of tempDirs.splice(0)) {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

function sseResponse(events: unknown[]): Response {
  const body = events.map((e) => `data: ${typeof e === "string" ? e : JSON.stringify(e)}\n\n`).join("");
  return new Response(body, {
    status: 200,
    headers: { "content-type": "text/event-stream" },
  });
}

test("uploadStore persists CSV uploads, summarizes numeric columns, and rejects traversal", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vt-upload-"));
  tempDirs.push(dir);
  process.env.UPLOAD_DIR = dir;

  const csv = "date,close,volume\n2026-10-01,2400,100000\n2026-10-02,2450,150000\n2026-10-03,2546,200000\n";
  const saved = saveUploadedFile(Buffer.from(csv, "utf8"), "tcs_prices.csv", "text/csv");
  assert.ok(saved.file_path.startsWith("/uploads/"));

  const read = readUploadedFile(saved.file_path) as Record<string, unknown>;
  assert.equal(read.ok, true);
  assert.equal(read.row_count, 3);
  const stats = read.numeric_summary as Record<string, { min: number; max: number; last: number }>;
  assert.equal(stats.close.min, 2400);
  assert.equal(stats.close.max, 2546);
  assert.equal(stats.close.last, 2546);

  const traversal = readUploadedFile("../../etc/passwd") as Record<string, unknown>;
  assert.equal(traversal.ok, false);
});

test("toolRegistry validates args, computes get_history analytics, and disables propose_order in Swarm", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  delete process.env.CORE_API_URL;

  const startSec = Math.floor(Date.UTC(2026, 8, 1, 18, 30) / 1000);
  const bars = Array.from({ length: 25 }, (_, i) => ({
    t: (startSec + i * 86_400) * 1000,
    o: 2300 + i * 10,
    h: 2320 + i * 10,
    l: 2290 + i * 10,
    c: 2305 + i * 10,
    v: 1_500_000,
  }));

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("/v1/history/NSE%3ATCS")) {
      return new Response(
        JSON.stringify({ instrument: "NSE:TCS", timeframe: "1d", source: "broker", broker: "upstox", bars }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    if (u.includes("/v1/instruments/resolve")) {
      return new Response(JSON.stringify({ query: "TCS", instrument_id: "NSE:TCS" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ error: { code: "no_healthy_broker", message: "down" } }), { status: 503 });
  }) as typeof fetch;

  const invalid = await executeAgentTool("get_history", { days: 65 });
  assert.equal(invalid.ok, false);

  const res = await executeAgentTool("get_history", { symbol: "TCS", days: 65 });
  assert.equal(res.ok, true);
  const data = res.data as { source: string; analytics: { bar_count: number; start_close: number; end_close: number; pct_change: number; sma_10: number; sma_20: number } };
  assert.equal(data.source, "gateway");
  assert.equal(data.analytics.bar_count, 25);
  assert.equal(data.analytics.start_close, 2305);
  assert.equal(data.analytics.end_close, 2545);
  assert.ok(data.analytics.pct_change > 10);
  assert.ok(data.analytics.sma_10 > data.analytics.sma_20);

  const swarmSpecs = getAgentToolSpecs({ includeProposal: false });
  assert.ok(!swarmSpecs.some((s) => s.function.name === "propose_order"));

  const blocked = await executeAgentTool(
    "propose_order",
    { symbol: "TCS", side: "BUY", quantity: 10, order_type: "LIMIT", price: 2500 },
    {},
    { allowProposal: false },
  );
  assert.equal(blocked.ok, false);

  const prop = await executeAgentTool("propose_order", {
    symbol: "TCS",
    side: "BUY",
    quantity: 10,
    order_type: "LIMIT",
    price: 2500,
  });
  assert.equal(prop.ok, true);
  const pData = prop.data as { proposal_id: string; confirmation_token: string; status: string };
  assert.equal(pData.status, "pending_confirmation");
  assert.ok(getPendingOrderProposal(pData.confirmation_token));
});

test("runOpenRouterOrchestrator runs multi-turn tool loop and cites real gateway history", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  delete process.env.CORE_API_URL;

  const startSec = Math.floor(Date.UTC(2026, 8, 1, 18, 30) / 1000);
  const bars = Array.from({ length: 12 }, (_, i) => ({
    t: (startSec + i * 86_400) * 1000,
    o: 2400 + i * 12,
    h: 2420 + i * 12,
    l: 2390 + i * 12,
    c: 2410 + i * 12,
    v: 2_000_000,
  }));

  let orTurn = 0;

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("openrouter.ai/api/v1/chat/completions")) {
      orTurn += 1;
      if (orTurn === 1) {
        return sseResponse([
          {
            model: "google/gemma-4-31b-it:free",
            choices: [
              {
                delta: {
                  content: "Checking TCS... ",
                  tool_calls: [
                    { index: 0, id: "call_1", type: "function", function: { name: "get_history", arguments: "{\"symbol\":\"TCS\",\"days\":65}" } },
                  ],
                },
                finish_reason: "tool_calls",
              },
            ],
            usage: { prompt_tokens: 100, completion_tokens: 20 },
          },
          "[DONE]",
        ]);
      }
      return sseResponse([
        {
          model: "google/gemma-4-31b-it:free",
          choices: [
            {
              delta: { content: "TCS moved from ₹2410.00 to ₹2542.00 (+5.48%) via gateway." },
              finish_reason: "stop",
            },
          ],
          usage: { prompt_tokens: 260, completion_tokens: 30 },
        },
        "[DONE]",
      ]);
    }
    if (u.includes("/v1/history/NSE%3ATCS")) {
      return new Response(
        JSON.stringify({ instrument: "NSE:TCS", timeframe: "1d", source: "broker", broker: "upstox", bars }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    return new Response(JSON.stringify({ error: { code: "down", message: "off" } }), { status: 503 });
  }) as typeof fetch;

  const events: string[] = [];
  const res = await runOpenRouterOrchestrator({
    baseUrl: "https://openrouter.ai/api/v1",
    apiKey: "sk-or-v1-test",
    model: "openrouter/free",
    messages: [{ role: "user", content: "what is price change trend for TCS over last 3 months?" }],
    onEvent: (ev) => events.push(ev),
  });

  assert.equal(orTurn, 2);
  assert.ok(events.includes("tool_call"));
  assert.ok(events.includes("tool_result"));
  assert.ok(events.includes("stream_reset"));
  assert.ok(events.includes("llm_usage"));
  assert.equal(res.toolTrail.length, 1);
  assert.equal(res.toolTrail[0].tool, "get_history");
  assert.equal(res.toolTrail[0].status, "ok");
  assert.equal(res.totalInputTokens, 360);
  assert.equal(res.totalOutputTokens, 50);
  assert.ok(res.fullText.includes("2542.00"));
});

test("runOpenRouterOrchestrator emits order.proposal when propose_order succeeds", async () => {
  resetGatewayCache();
  process.env.GATEWAY_URL = "http://gw.test";
  delete process.env.CORE_API_URL;

  let orTurn = 0;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes("openrouter.ai/api/v1/chat/completions")) {
      orTurn += 1;
      if (orTurn === 1) {
        return sseResponse([
          {
            model: "google/gemma-4-31b-it:free",
            choices: [
              {
                delta: {
                  content: "Proposing the order for your review... ",
                  tool_calls: [
                    {
                      index: 0,
                      id: "call_9",
                      type: "function",
                      function: {
                        name: "propose_order",
                        arguments: JSON.stringify({
                          symbol: "TCS",
                          side: "BUY",
                          quantity: 10,
                          order_type: "LIMIT",
                          price: 2500,
                          product: "CNC",
                        }),
                      },
                    },
                  ],
                },
                finish_reason: "tool_calls",
              },
            ],
            usage: { prompt_tokens: 90, completion_tokens: 15 },
          },
          "[DONE]",
        ]);
      }
      return sseResponse([
        {
          model: "google/gemma-4-31b-it:free",
          choices: [{ delta: { content: "Proposal ready for your review." }, finish_reason: "stop" }],
          usage: { prompt_tokens: 200, completion_tokens: 10 },
        },
        "[DONE]",
      ]);
    }
    if (u.includes("/v1/instruments/resolve")) {
      return new Response(JSON.stringify({ query: "TCS", instrument_id: "NSE:TCS" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ error: { code: "down", message: "off" } }), { status: 503 });
  }) as typeof fetch;

  const events: Array<{ ev: string; data: Record<string, unknown> }> = [];
  await runOpenRouterOrchestrator({
    baseUrl: "https://openrouter.ai/api/v1",
    apiKey: "sk-or-v1-test",
    model: "openrouter/free",
    messages: [{ role: "user", content: "propose buying 10 TCS at 2500" }],
    onEvent: (ev, data) => events.push({ ev, data }),
  });

  const evt = events.find((e) => e.ev === "order.proposal");
  assert.ok(evt, "expected an order.proposal event");
  assert.equal(evt.data.instrument, "NSE:TCS");
  assert.equal(typeof evt.data.confirmation_token, "string");
  assert.equal(evt.data.status, "pending_confirmation");
});

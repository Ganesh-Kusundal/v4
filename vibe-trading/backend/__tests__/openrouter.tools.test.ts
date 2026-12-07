import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { callOpenRouterCompletion, streamOpenRouterCompletion } from "../services/openrouter.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

function sseResponse(events: unknown[]): Response {
  const body = events.map((e) => `data: ${typeof e === "string" ? e : JSON.stringify(e)}\n\n`).join("");
  const encoder = new TextEncoder();
  const stream = new ReadableStream({
    start(controller) {
      // Split deliberately across chunks to verify incremental JSON/argument assembly
      const half = Math.floor(body.length / 2);
      controller.enqueue(encoder.encode(body.slice(0, half)));
      controller.enqueue(encoder.encode(body.slice(half)));
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "content-type": "text/event-stream" },
  });
}

test("streamOpenRouterCompletion assembles split delta.tool_calls and usage", async () => {
  globalThis.fetch = (async () =>
    sseResponse([
      {
        model: "google/gemma-4-31b-it:free",
        choices: [
          {
            delta: {
              content: "Checking ",
              tool_calls: [{ index: 0, id: "call_tcs_1", type: "function", function: { name: "get_hist", arguments: "{\"sym" } }],
            },
          },
        ],
      },
      {
        choices: [
          {
            delta: {
              tool_calls: [{ index: 0, function: { name: "ory", arguments: "bol\":\"TCS\",\"days\":65}" } }],
            },
          },
        ],
      },
      {
        choices: [
          {
            delta: {
              tool_calls: [{ index: 1, id: "call_tcs_2", type: "function", function: { name: "get_quote", arguments: "{\"symbol\":\"TCS\"}" } }],
            },
            finish_reason: "tool_calls",
          },
        ],
      },
      { usage: { prompt_tokens: 120, completion_tokens: 45 } },
      "[DONE]",
    ])) as typeof fetch;

  let textOut = "";
  const res = await streamOpenRouterCompletion({
    apiKey: "sk-or-v1-test",
    model: "openrouter/free",
    messages: [{ role: "user", content: "TCS 3M trend?" }],
    tools: [
      {
        type: "function",
        function: { name: "get_history", description: "h", parameters: { type: "object", properties: {} } },
      },
    ],
    onTextDelta: (d) => {
      textOut += d;
    },
  });

  assert.equal(textOut, "Checking ");
  assert.equal(res.resolvedModel, "google/gemma-4-31b-it:free");
  assert.equal(res.finishReason, "tool_calls");
  assert.equal(res.inputTokens, 120);
  assert.equal(res.outputTokens, 45);
  assert.equal(res.toolCalls.length, 2);
  assert.deepEqual(res.toolCalls[0], {
    id: "call_tcs_1",
    type: "function",
    function: { name: "get_history", arguments: "{\"symbol\":\"TCS\",\"days\":65}" },
  });
  assert.deepEqual(res.toolCalls[1], {
    id: "call_tcs_2",
    type: "function",
    function: { name: "get_quote", arguments: "{\"symbol\":\"TCS\"}" },
  });
});

test("streamOpenRouterCompletion falls back cleanly when selected model rejects tools", async () => {
  const modelsRequested: string[] = [];
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body ?? "{}")) as { model?: string; tools?: unknown[] };
    modelsRequested.push(`${body.model}:${Boolean(body.tools)}`);
    if (body.model === "custom/no-tools-model") {
      return new Response(JSON.stringify({ error: { message: "No endpoints found that support tool use" } }), {
        status: 404,
      });
    }
    return sseResponse([
      { model: "nvidia/nemotron-3.5-lightning:free", choices: [{ delta: { content: "Recovered answer" }, finish_reason: "stop" }] },
      "[DONE]",
    ]);
  }) as typeof fetch;

  const res = await streamOpenRouterCompletion({
    apiKey: "sk-or-v1-test",
    model: "custom/no-tools-model",
    messages: [{ role: "user", content: "hi" }],
    tools: [
      { type: "function", function: { name: "get_quote", description: "q", parameters: { type: "object", properties: {} } } },
    ],
    onTextDelta: () => {},
  });

  assert.deepEqual(modelsRequested, ["custom/no-tools-model:true", "openrouter/free:true"]);
  assert.equal(res.fullText, "Recovered answer");
  assert.equal(res.resolvedModel, "nvidia/nemotron-3.5-lightning:free");
});

test("callOpenRouterCompletion parses non-streaming tool_calls for Swarm agents", async () => {
  globalThis.fetch = (async () =>
    new Response(
      JSON.stringify({
        model: "google/gemma-4-31b-it:free",
        choices: [
          {
            finish_reason: "tool_calls",
            message: {
              content: null,
              tool_calls: [
                { id: "c1", type: "function", function: { name: "get_quote", arguments: "{\"symbol\":\"TCS\"}" } },
              ],
            },
          },
        ],
        usage: { prompt_tokens: 50, completion_tokens: 18 },
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    )) as typeof fetch;

  const res = await callOpenRouterCompletion({
    apiKey: "sk-or-v1-test",
    model: "openrouter/free",
    messages: [{ role: "user", content: "Analyze TCS" }],
    tools: [
      { type: "function", function: { name: "get_quote", description: "q", parameters: { type: "object", properties: {} } } },
    ],
  });

  assert.equal(res.toolCalls.length, 1);
  assert.equal(res.toolCalls[0].function.name, "get_quote");
  assert.equal(res.finishReason, "tool_calls");
});

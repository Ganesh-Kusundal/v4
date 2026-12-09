import assert from "node:assert/strict";
import type { Server } from "node:http";
import { after, before, test } from "node:test";
import express from "express";

import { createWorkspaceRouter } from "../routes/workspaceRoutes.ts";
import { channelState } from "../services/state.ts";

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
  channelState.channels.telegram.enabled = false;
});

// No telegram/discord/email delivery adapter exists anywhere in this build.
// The runtime control endpoints used to fabricate `{status:"ok"}` /
// `{ok:true}` responses and flip an in-memory `running` flag — honest absence
// means 404, the same as any route that does not exist.
const REMOVED_ENDPOINTS: Array<{ method: string; path: string }> = [
  { method: "POST", path: "/channels/start" },
  { method: "POST", path: "/channels/stop" },
  { method: "POST", path: "/channels/pairing/command" },
  { method: "POST", path: "/channels/telegram/test" },
  { method: "POST", path: "/channels/discord/test" },
  { method: "POST", path: "/channels/email/test" },
];

for (const { method, path } of REMOVED_ENDPOINTS) {
  test(`${method} ${path} returns 404 (no adapter implemented)`, async () => {
    const res = await fetch(`${base}${path}`, { method });
    assert.equal(res.status, 404);
  });
}

test("GET /channels/status never reports running or adapter-configured channels", async () => {
  const res = await fetch(`${base}/channels/status`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as {
    running?: boolean;
    channels?: Record<string, Record<string, unknown>>;
  };
  assert.equal(body.running, false);
  const channels = Object.values(body.channels ?? {});
  assert.ok(channels.length > 0, "expected the known channel entries");
  for (const channel of channels) {
    assert.equal(channel.configured, false);
    assert.equal(channel.loaded, false);
    assert.equal(channel.running, false);
    assert.equal(channel.available, false);
  }
});

test("GET /channels/config reports config-only entries (no test, no SDK)", async () => {
  const res = await fetch(`${base}/channels/config`);
  assert.equal(res.status, 200);
  const body = (await res.json()) as {
    runtime_running?: boolean;
    channels?: Record<string, Record<string, unknown>>;
  };
  assert.equal(body.runtime_running, false);
  const channels = Object.values(body.channels ?? {});
  assert.ok(channels.length > 0, "expected the known channel entries");
  for (const entry of channels) {
    assert.equal(entry.supports_test, false);
    assert.equal(entry.sdk_available, false);
    assert.equal(entry.loaded, false);
    assert.equal(entry.available, false);
  }
});

test("PUT /channels/config/:name persists the enabled flag and stays honest", async () => {
  channelState.channels.telegram.enabled = false;
  const res = await fetch(`${base}/channels/config/telegram`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ config: { enabled: true } }),
  });
  assert.equal(res.status, 200);
  const body = (await res.json()) as { applied?: string };
  assert.equal(body.applied, "stored");
  assert.equal(channelState.channels.telegram.enabled, true);

  // Persisted intent must not leak into runtime claims.
  const status = (await (await fetch(`${base}/channels/status`)).json()) as {
    channels?: Record<string, Record<string, unknown>>;
  };
  assert.equal(status.channels?.telegram?.enabled, true);
  assert.equal(status.channels?.telegram?.configured, false);
  assert.equal(status.channels?.telegram?.running, false);
});

test("PUT /channels/config/:name rejects a body with nothing persistable", async () => {
  // Only config.enabled is stored in this build; other keys used to be
  // silently discarded while the response still claimed applied:"stored".
  for (const config of [{}, { token: "should-not-be-stored" }, { enabled: "yes" }]) {
    const res = await fetch(`${base}/channels/config/telegram`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ config }),
    });
    assert.equal(res.status, 400, `config ${JSON.stringify(config)} must be rejected`);
  }
  assert.equal(
    (channelState.channels.telegram as Record<string, unknown>).token,
    undefined,
    "nothing was silently stored",
  );
});

test("PUT /channels/config/:name returns 404 for an unknown channel", async () => {
  const res = await fetch(`${base}/channels/config/notachannel`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ config: { enabled: true } }),
  });
  assert.equal(res.status, 404);
});

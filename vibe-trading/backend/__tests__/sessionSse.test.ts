import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import test from "node:test";
import type { Response } from "express";
import {
  attachSessionSse,
  deleteSession,
  getSession,
  listSessions,
} from "../services/geminiAgent.ts";

class MockSseResponse extends EventEmitter {
  headers = new Map<string, string>();
  chunks: string[] = [];
  ended = false;
  flushed = false;
  timeoutMs: number | null = null;

  setTimeout(ms: number) {
    this.timeoutMs = ms;
    return this;
  }

  setHeader(name: string, value: string) {
    this.headers.set(name.toLowerCase(), value);
    return this;
  }

  flushHeaders() {
    this.flushed = true;
  }

  write(chunk: string) {
    this.chunks.push(chunk);
    return true;
  }

  end() {
    this.ended = true;
    return this;
  }
}

test("attachSessionSse keeps unknown session stream open and registers it under sid without leaking sessions", () => {
  const sid = "sess_stale_after_restart";
  deleteSession(sid);
  const initialCount = listSessions().length;
  const res = new MockSseResponse();

  try {
    attachSessionSse(sid, res as unknown as Response);

    const session = getSession(sid);
    assert.ok(session, "session should be created and stored under requested sid");
    assert.equal(listSessions().length, initialCount + 1, "should not leak extra random sessions");
    assert.equal(res.ended, false, "SSE stream must remain open");
    assert.equal(res.timeoutMs, 0, "SSE response timeout should be disabled");
    assert.equal(res.headers.get("content-type"), "text/event-stream");
    assert.equal(res.headers.get("x-accel-buffering"), "no");
    assert.equal(res.flushed, true);
    assert.ok(
      res.chunks.some((c) => c.includes("event: heartbeat")),
      "initial heartbeat should be emitted",
    );
    assert.equal(session.listeners.size, 1);

    res.emit("close");
    assert.equal(session.listeners.size, 0, "listener should be removed on close");
  } finally {
    res.emit("close");
    deleteSession(sid);
  }
});

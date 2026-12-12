import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Envelope } from "@/lib/stream";

const fake = vi.hoisted(() => {
  const listeners = new Set<(e: Envelope) => void>();
  const statusListeners = new Set<(s: string) => void>();
  return {
    listeners,
    statusListeners,
    client: {
      on: vi.fn((listener: (e: Envelope) => void) => {
        listeners.add(listener);
        return () => listeners.delete(listener);
      }),
      onStatus: vi.fn((listener: (s: string) => void) => {
        statusListeners.add(listener);
        return () => statusListeners.delete(listener);
      }),
      status: "live" as string,
    },
    emit(envelope: Envelope) {
      for (const listener of [...listeners]) listener(envelope);
    },
  };
});

vi.mock("@/lib/stream", () => ({
  getStreamClient: () => fake.client,
}));

import { useSSE } from "../useSSE";

function agentEnvelope(kind: string, id: number, data: Record<string, unknown>, sessionId = "s1"): Envelope {
  return {
    v: 1,
    stream: "live",
    seq: id,
    type: `agent.${kind}`,
    payload: { type: `agent.${kind}`, session_id: sessionId, id, data },
  };
}

describe("useSSE (agent stream adapter)", () => {
  beforeEach(() => {
    fake.listeners.clear();
    fake.statusListeners.clear();
    vi.clearAllMocks();
  });

  it("dispatches core agent envelopes to page handlers by translated kind", () => {
    const { result } = renderHook(() => useSSE());
    const onText = vi.fn();
    const onTool = vi.fn();
    const onDone = vi.fn();

    act(() => {
      result.current.connect("/api/agent/sessions/s1/events", {
        text_delta: onText,
        tool_call: onTool,
        "attempt.completed": onDone,
      });
    });

    act(() => {
      fake.emit(agentEnvelope("message.delta", 1, { text: "hello" }));
      fake.emit(agentEnvelope("tool.started", 2, { call_id: "c1", tool: "backtest", args: { symbol: "RELIANCE" } }));
      fake.emit(agentEnvelope("turn.done", 3, { text: "final" }));
    });

    expect(onText).toHaveBeenCalledWith(expect.objectContaining({ delta: "hello" }));
    expect(onTool).toHaveBeenCalledWith(expect.objectContaining({ tool: "backtest", call_id: "c1" }));
    expect(onDone).toHaveBeenCalledWith(expect.objectContaining({ summary: "final" }));
  });

  it("dedupes replayed agent events by per-session id", () => {
    const { result } = renderHook(() => useSSE());
    const onText = vi.fn();
    act(() => {
      result.current.connect("/api/agent/sessions/s1/events", { text_delta: onText });
    });
    act(() => {
      fake.emit(agentEnvelope("message.delta", 7, { text: "once" }));
      fake.emit(agentEnvelope("message.delta", 7, { text: "once" }));
      fake.emit(agentEnvelope("message.delta", 6, { text: "stale" }));
    });
    expect(onText).toHaveBeenCalledTimes(1);
  });

  it("ignores envelopes for other sessions", () => {
    const { result } = renderHook(() => useSSE());
    const onText = vi.fn();
    act(() => {
      result.current.connect("/api/agent/sessions/s1/events", { text_delta: onText });
    });
    act(() => {
      fake.emit(agentEnvelope("message.delta", 1, { text: "nope" }, "other"));
    });
    expect(onText).not.toHaveBeenCalled();
  });

  it("reports disconnect and stops dispatching after disconnect", () => {
    const { result } = renderHook(() => useSSE());
    const onText = vi.fn();
    const statuses: string[] = [];
    result.current.onStatusChange((s) => statuses.push(s));

    act(() => {
      result.current.connect("/api/agent/sessions/s1/events", { text_delta: onText });
    });
    act(() => {
      result.current.disconnect();
    });

    expect(statuses).toContain("disconnected");
    act(() => {
      fake.emit(agentEnvelope("message.delta", 1, { text: "late" }));
    });
    expect(onText).not.toHaveBeenCalled();
  });
});

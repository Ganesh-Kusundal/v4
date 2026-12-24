// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DrawingsDocument } from "openalgo-charts/draw";
import { WorkspaceDrawings } from "../drawings";

const line = { version: 2, drawings: [{ id: "a" }] } as unknown as DrawingsDocument;
const json = (payload: unknown, status = 200) =>
  new Response(JSON.stringify(payload), { status, headers: { "content-type": "application/json" } });

let stored: unknown; // what GET answers with; undefined is a 404
const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
  if (init?.method === "PUT") return json({ layout_id: "x", revision: 1 });
  return stored === undefined ? json({}, 404) : json({ data: stored, revision: 3 });
});
const puts = () =>
  fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT").map(([url, init]) => ({ url, body: JSON.parse(String(init?.body)) }));

beforeEach(() => {
  vi.useFakeTimers();
  stored = undefined;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("WorkspaceDrawings", () => {
  it("get returns null before prime, and the stored document after it", async () => {
    stored = line;
    const drawings = new WorkspaceDrawings();
    expect(drawings.get("NSE:INFY")).toBeNull();
    await drawings.prime("NSE:INFY");
    expect(drawings.get("NSE:INFY")).toEqual(line);
  });

  it("stores M&M under workspace:drawings:NSE:M%26M and requests it URL-encoded", async () => {
    const drawings = new WorkspaceDrawings();
    await drawings.prime("NSE:M%26M");
    expect(drawings.set("NSE:M%26M", line)).toBe(true);
    expect(drawings.get("NSE:M%26M")).toEqual(line);
    await vi.advanceTimersByTimeAsync(1_000);
    const url = "/api/charts/workspace/workspace%3Adrawings%3ANSE%3AM%2526M";
    expect(fetchMock.mock.calls[0][0]).toBe(url);
    expect(puts()).toEqual([{ url, body: { data: line, revision: null, force: false } }]);
  });

  it("saves nothing for a stock whose drawings were never touched", async () => {
    const drawings = new WorkspaceDrawings();
    drawings.remove("NSE:TCS");
    await drawings.prime("NSE:INFY");
    drawings.remove("NSE:INFY");
    await vi.advanceTimersByTimeAsync(20_000);
    expect(drawings.get("NSE:INFY")).toBeNull();
    expect(puts()).toEqual([]);
  });

  it("saves the empty document, not null, when the last drawing is removed", async () => {
    stored = line;
    const drawings = new WorkspaceDrawings();
    await drawings.prime("NSE:INFY");
    drawings.remove("NSE:INFY");
    await vi.advanceTimersByTimeAsync(1_000);
    expect(puts().map((put) => put.body.data)).toEqual([{ version: 2, drawings: [] }]);
  });

  it("replaces an unreadable stored document with an object, never null", async () => {
    stored = { version: 9 };
    const drawings = new WorkspaceDrawings();
    await drawings.prime("NSE:INFY");
    expect(drawings.document("NSE:INFY").snapshot.status).toBe("unreadable");
    expect(drawings.get("NSE:INFY")).toBeNull();
    await drawings.document("NSE:INFY").keepMine();
    expect(puts().map((put) => put.body.data)).toEqual([{ version: 2, drawings: [] }]);
  });

  it("keeps a new drawing when the stock is shown again while it is being saved", async () => {
    stored = line;
    const drawings = new WorkspaceDrawings();
    await drawings.prime("NSE:INFY");
    const two = { version: 2, drawings: [{ id: "a" }, { id: "b" }] } as unknown as DrawingsDocument;
    drawings.set("NSE:INFY", two);
    await drawings.prime("NSE:TCS");
    // The read for INFY is answered with the old document after the save has gone out.
    let answer!: (response: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)));
    const shownAgain = drawings.prime("NSE:INFY");
    await vi.advanceTimersByTimeAsync(1_000);
    answer(json({ data: line, revision: 3 }));
    await shownAgain;
    expect(drawings.get("NSE:INFY")).toEqual(two);
    drawings.set("NSE:INFY", line);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(puts().map((put) => put.body.revision)).toEqual([3, 1]);
  });
});

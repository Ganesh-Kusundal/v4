import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { SavedDocument } from "../savedDocument";

type Doc = { name: string };
const parse = (raw: unknown): Doc | null =>
  typeof (raw as Doc | null)?.name === "string" ? (raw as Doc) : null;
const fallback: Doc = { name: "default" };

const get = vi.spyOn(api, "getSavedWorkspace");
const put = vi.spyOn(api, "putSavedWorkspace");
const conflict = new ApiError("stale revision", 409);
const down = new ApiError("down", 0, "network_error");

async function open(stored: { data: unknown; revision: number } | null = { data: { name: "stored" }, revision: 4 }) {
  get.mockResolvedValueOnce(stored);
  const doc = new SavedDocument("workspace:test", parse, fallback);
  await doc.load();
  return doc;
}
async function inConflict() {
  const doc = await open();
  put.mockRejectedValueOnce(conflict);
  doc.set({ name: "mine" });
  await vi.advanceTimersByTimeAsync(1000);
  return doc;
}
/** The next read answers only when the returned function is called. */
function slowRead() {
  let answer!: (stored: { data: unknown; revision: number } | null) => void;
  get.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  return answer;
}
const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

beforeEach(() => {
  vi.useFakeTimers();
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({ revision: 5 });
});
afterEach(() => {
  vi.clearAllTimers();
  vi.useRealTimers();
});

describe("SavedDocument", () => {
  it("saves once, 1 s after the last of several changes, with the loaded revision", async () => {
    const doc = await open();
    expect(doc.snapshot).toEqual({ status: "ready", value: { name: "stored" } });
    doc.set({ name: "a" });
    await wait(900);
    doc.set({ name: "b" });
    await wait(999);
    expect(put).not.toHaveBeenCalled();
    await wait(1);
    expect(put.mock.calls).toEqual([["workspace:test", { data: { name: "b" }, revision: 4, force: false }]]);
  });

  it("sends revision null for a document that was never saved", async () => {
    const doc = await open(null);
    expect(doc.snapshot).toEqual({ status: "ready", value: fallback });
    doc.set({ name: "a" });
    await wait(1000);
    expect(put.mock.calls[0][1].revision).toBeNull();
  });

  it("never has two saves in flight; a change during a save goes out after it, with the new revision", async () => {
    const doc = await open();
    let finish!: (saved: { revision: number }) => void;
    put.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    doc.set({ name: "a" });
    await wait(1000);
    doc.set({ name: "b" });
    await wait(5000);
    void doc.flush();
    expect(put).toHaveBeenCalledTimes(1);
    finish({ revision: 9 });
    await wait(0);
    expect(put).toHaveBeenCalledTimes(2);
    expect(put.mock.calls[1][1]).toEqual({ data: { name: "b" }, revision: 9, force: false });
  });

  it("stops saving on a 409 and shows conflict, keeping my value", async () => {
    const doc = await open();
    put.mockRejectedValueOnce(conflict);
    doc.set({ name: "mine" });
    await wait(1000);
    doc.set({ name: "mine too" });
    await doc.flush();
    await wait(60_000);
    expect(put).toHaveBeenCalledTimes(1);
    expect(doc.snapshot).toEqual({ status: "conflict", value: { name: "mine too" } });
  });

  it("loadTheirs replaces my value and adopts their revision", async () => {
    const doc = await open();
    put.mockRejectedValueOnce(conflict);
    doc.set({ name: "mine" });
    await wait(1000);
    get.mockResolvedValueOnce({ data: { name: "theirs" }, revision: 7 });
    await doc.loadTheirs();
    expect(doc.snapshot).toEqual({ status: "ready", value: { name: "theirs" } });
    doc.set({ name: "next" });
    await wait(1000);
    expect(put.mock.calls[1][1]).toEqual({ data: { name: "next" }, revision: 7, force: false });
  });

  it("stays in conflict when theirs cannot be fetched", async () => {
    const doc = await open();
    put.mockRejectedValueOnce(conflict);
    doc.set({ name: "mine" });
    await wait(1000);
    get.mockRejectedValueOnce(down);
    await doc.loadTheirs();
    expect(doc.snapshot).toEqual({ status: "conflict", value: { name: "mine" } });
  });

  it("keepMine saves mine with force and adopts the returned revision", async () => {
    const doc = await open();
    put.mockRejectedValueOnce(conflict);
    doc.set({ name: "mine" });
    await wait(1000);
    put.mockRejectedValueOnce(down).mockResolvedValueOnce({ revision: 8 });
    await doc.keepMine();
    expect(doc.snapshot.status).toBe("notSaved");
    await wait(10_000);
    expect(put.mock.calls[2][1]).toEqual({ data: { name: "mine" }, revision: 4, force: true });
    expect(doc.snapshot.status).toBe("ready");
    doc.set({ name: "next" });
    await wait(1000);
    expect(put.mock.calls[3][1]).toEqual({ data: { name: "next" }, revision: 8, force: false });
  });

  it("keeps the value when the backend is down, shows notSaved, retries every 10 s and then shows ready", async () => {
    const doc = await open();
    const listener = vi.fn();
    doc.subscribe(listener);
    put.mockRejectedValueOnce(down).mockRejectedValueOnce(down);
    doc.set({ name: "a" });
    await wait(1000);
    expect(doc.snapshot).toEqual({ status: "notSaved", value: { name: "a" } });
    await wait(9999);
    expect(put).toHaveBeenCalledTimes(1);
    await wait(1);
    expect(put).toHaveBeenCalledTimes(2);
    await wait(10_000);
    expect(put).toHaveBeenCalledTimes(3);
    expect(doc.snapshot).toEqual({ status: "ready", value: { name: "a" } });
    expect(listener).toHaveBeenCalled();
  });

  it("does not retry a value that is too large, but saves the next change", async () => {
    const doc = await open();
    put.mockRejectedValueOnce(new ApiError("too large", 413));
    doc.set({ name: "big" });
    await wait(60_000);
    expect(put).toHaveBeenCalledTimes(1);
    expect(doc.snapshot.status).toBe("notSaved");
    doc.set({ name: "small" });
    await wait(1000);
    expect(doc.snapshot.status).toBe("ready");
  });

  it("reads the stored document again after a failed load, without saving the fallback over it", async () => {
    get.mockRejectedValueOnce(down).mockRejectedValueOnce(down);
    const doc = new SavedDocument("workspace:test", parse, fallback);
    await expect(doc.load()).resolves.toEqual(fallback);
    expect(doc.snapshot.status).toBe("loading");
    await doc.flush();
    await wait(10_000);
    expect(doc.snapshot.status).toBe("loading");
    get.mockResolvedValueOnce({ data: { name: "stored" }, revision: 4 });
    await wait(10_000);
    expect(doc.snapshot).toEqual({ status: "ready", value: { name: "stored" } });
    expect(put).not.toHaveBeenCalled();
  });

  it("keeps a change made after a failed load, and shows notSaved and then conflict as its save goes", async () => {
    get.mockRejectedValueOnce(down);
    const doc = new SavedDocument("workspace:test", parse, fallback);
    await doc.load();
    put.mockRejectedValueOnce(down).mockRejectedValueOnce(conflict);
    doc.set({ name: "mine" });
    await wait(1000);
    expect(doc.snapshot).toEqual({ status: "notSaved", value: { name: "mine" } });
    await wait(10_000);
    expect(doc.snapshot).toEqual({ status: "conflict", value: { name: "mine" } });
    expect(get).toHaveBeenCalledTimes(2); // the load, and the look at what caused the 409
  });

  it("never adopts the stored document over a change made before it arrived", async () => {
    let arrive!: (stored: { data: unknown; revision: number }) => void;
    get.mockReturnValueOnce(new Promise((resolve) => (arrive = resolve)));
    const doc = new SavedDocument("workspace:test", parse, fallback);
    const loading = doc.load();
    doc.set({ name: "mine" });
    put.mockRejectedValueOnce(conflict);
    arrive({ data: { name: "stored" }, revision: 4 });
    await loading;
    await wait(1000);
    expect(put.mock.calls[0][1].revision).toBeNull();
    expect(doc.snapshot).toEqual({ status: "conflict", value: { name: "mine" } });
  });

  it("keeps a change that was already saved when a slow load answers afterwards", async () => {
    let arrive!: (stored: null) => void;
    get.mockReturnValueOnce(new Promise((resolve) => (arrive = resolve)));
    const doc = new SavedDocument("workspace:test", parse, fallback);
    const loading = doc.load();
    doc.set({ name: "mine" });
    await wait(1000);
    arrive(null);
    await loading;
    expect(doc.snapshot).toEqual({ status: "ready", value: { name: "mine" } });
  });

  it("treats a missing document as ready, not unreadable, when the fallback is null", async () => {
    get.mockResolvedValueOnce(null);
    const doc = new SavedDocument<Doc | null>("workspace:test", parse, null);
    await doc.load();
    expect(doc.snapshot).toEqual({ status: "ready", value: null });
    doc.set({ name: "a" });
    await wait(1200);
    expect(put.mock.calls[0][1]).toEqual({ data: { name: "a" }, revision: null, force: false });
  });

  it("drops a late answer to Load theirs once the person has chosen Keep mine", async () => {
    const doc = await inConflict();
    const theirs = slowRead();
    const loading = doc.loadTheirs();
    put.mockResolvedValueOnce({ revision: 8 });
    await doc.keepMine();
    theirs({ data: { name: "theirs" }, revision: 7 });
    await loading;
    expect(doc.snapshot).toEqual({ status: "ready", value: { name: "mine" } });
    doc.set({ name: "next" });
    await wait(1000);
    expect(put.mock.calls[2][1].revision).toBe(8);
  });

  it("drops the second answer to Load theirs, keeping an edit made after the first", async () => {
    const doc = await inConflict();
    const first = slowRead();
    const second = slowRead();
    const one = doc.loadTheirs();
    const two = doc.loadTheirs();
    first({ data: { name: "theirs" }, revision: 7 });
    await one;
    doc.set({ name: "edit" });
    second({ data: { name: "theirs" }, revision: 7 });
    await two;
    expect(doc.snapshot).toEqual({ status: "ready", value: { name: "edit" } });
    await wait(1000);
    expect(put.mock.calls[1][1]).toEqual({ data: { name: "edit" }, revision: 7, force: false });
  });

  it("waits for a save in flight before loading again", async () => {
    const doc = await open();
    let finish!: (saved: { revision: number }) => void;
    put.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    doc.set({ name: "new" });
    await wait(1000);
    // The server answers with whatever it holds at the moment of the read.
    let held = { data: { name: "stored" }, revision: 4 };
    get.mockImplementationOnce(async () => held);
    const loading = doc.load();
    held = { data: { name: "new" }, revision: 5 };
    finish({ revision: 5 });
    await loading;
    expect(doc.snapshot).toEqual({ status: "ready", value: { name: "new" } });
  });

  it("saves a smaller change made while a too-large save was in flight", async () => {
    const doc = await open();
    let refuse!: (error: ApiError) => void;
    put.mockReturnValueOnce(new Promise((_, reject) => (refuse = reject)));
    doc.set({ name: "big" });
    await wait(1000);
    doc.set({ name: "small" });
    await wait(1000);
    refuse(new ApiError("too large", 413));
    await wait(1000);
    expect(put.mock.calls[1]?.[1].data).toEqual({ name: "small" });
    expect(doc.snapshot.status).toBe("ready");
  });

  it("treats a parser that throws as unreadable, not as a failed load", async () => {
    get.mockResolvedValueOnce({ data: {}, revision: 3 });
    const doc = new SavedDocument<Doc>(
      "workspace:test",
      () => {
        throw new Error("bad shape");
      },
      fallback,
    );
    await expect(doc.load()).resolves.toEqual(fallback);
    expect(doc.snapshot.status).toBe("unreadable");
    doc.set({ name: "a" });
    await wait(60_000);
    expect(put).not.toHaveBeenCalled();
  });

  it("opens an unreadable document with the fallback and does not save changes until keepMine", async () => {
    const doc = await open({ data: { nonsense: true }, revision: 3 });
    expect(doc.snapshot).toEqual({ status: "unreadable", value: fallback });
    doc.set({ name: "a" });
    await wait(60_000);
    await doc.flush();
    expect(put).not.toHaveBeenCalled();
    await doc.keepMine();
    expect(put.mock.calls[0][1]).toEqual({ data: { name: "a" }, revision: 3, force: true });
    expect(doc.snapshot.status).toBe("ready");
  });

  it("saves a pending change at once when the page is hidden", async () => {
    const doc = await open();
    doc.set({ name: "hidden" });
    const state = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    document.dispatchEvent(new Event("visibilitychange"));
    // Documents left open by earlier tests hear the event too, so look for this value.
    expect(put).toHaveBeenCalledWith("workspace:test", { data: { name: "hidden" }, revision: 4, force: false });
    state.mockRestore();
  });

  describe("a change saved while a read was running", () => {
    const stored = { data: { name: "stored" }, revision: 4 };
    /** The change is still on screen, and the next PUT builds on its revision. */
    async function expectKept(doc: SavedDocument<Doc>) {
      expect(doc.snapshot).toEqual({ status: "ready", value: { name: "new" } });
      doc.set({ name: "next" });
      await wait(1000);
      expect(put.mock.lastCall?.[1].revision).toBe(5);
    }

    it("survives a read that answers after the save", async () => {
      const doc = await open();
      doc.set({ name: "new" });
      const answer = slowRead();
      const loading = doc.load();
      await wait(1000);
      answer(stored);
      await loading;
      await expectKept(doc);
    });

    it("survives a read that answers while the save is in flight", async () => {
      const doc = await open();
      let finish!: (saved: { revision: number }) => void;
      put.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
      doc.set({ name: "new" });
      const answer = slowRead();
      const loading = doc.load();
      await wait(1000);
      answer(stored);
      await loading;
      finish({ revision: 5 });
      await wait(0);
      await expectKept(doc);
    });

    it("survives a read overtaken by the retry of a failed save", async () => {
      const doc = await open();
      put.mockRejectedValueOnce(down);
      doc.set({ name: "new" });
      await wait(1000);
      expect(doc.snapshot.status).toBe("notSaved");
      const answer = slowRead();
      const loading = doc.load();
      await wait(10_000);
      answer(stored);
      await loading;
      await expectKept(doc);
    });

    it("survives a first read that finds nothing stored", async () => {
      const answer = slowRead();
      const doc = new SavedDocument("workspace:test", parse, fallback);
      doc.set({ name: "new" });
      const loading = doc.load();
      await wait(1000);
      answer(null);
      await loading;
      await expectKept(doc);
    });
  });

  describe("a 409", () => {
    type View = { stock: string; drawn: string };
    const base: View = { stock: "INFY", drawn: "line" };
    const mine: View = { stock: "TCS", drawn: "line" };
    const parseView = (raw: unknown) => (typeof (raw as View | null)?.stock === "string" ? (raw as View) : null);
    async function openView(same?: (a: View, b: View) => boolean) {
      get.mockResolvedValueOnce({ data: base, revision: 4 });
      const doc = new SavedDocument<View>("workspace:test", parseView, base, same);
      await doc.load();
      return doc;
    }
    const sameDrawn = (a: View, b: View) => a.drawn === b.drawn;
    const theirs = { data: { stock: "SBIN", drawn: "line" }, revision: 7 };

    it("sends mine again, still checking the revision, when the other tab changed only the stock", async () => {
      const doc = await openView(sameDrawn);
      const seen: string[] = [];
      doc.subscribe(() => seen.push(doc.snapshot.status));
      get.mockResolvedValueOnce(theirs);
      put.mockRejectedValueOnce(conflict).mockResolvedValueOnce({ revision: 8 });
      doc.set(mine);
      await wait(1000);
      expect(put.mock.calls[1]?.[1]).toEqual({ data: mine, revision: 7, force: false });
      expect(doc.snapshot).toEqual({ status: "ready", value: mine });
      expect(seen).not.toContain("conflict");
      await wait(60_000);
      expect(put).toHaveBeenCalledTimes(2);
    });

    it("is a conflict when the other tab drew something, now or after an earlier change of stock", async () => {
      const doc = await openView(sameDrawn);
      get.mockResolvedValueOnce(theirs);
      put.mockRejectedValueOnce(conflict);
      doc.set(mine);
      await wait(1000);
      get.mockResolvedValueOnce({ data: { stock: "SBIN", drawn: "line, box" }, revision: 9 });
      put.mockRejectedValueOnce(conflict);
      doc.set({ ...mine, stock: "ITC" });
      await wait(1000);
      expect(put).toHaveBeenCalledTimes(3);
      expect(doc.snapshot).toEqual({ status: "conflict", value: { ...mine, stock: "ITC" } });
    });

    it("compares with the value last saved, so what I drew myself is not a difference", async () => {
      const doc = await openView(sameDrawn);
      doc.set({ stock: "TCS", drawn: "mine" });
      await wait(1000);
      get.mockResolvedValueOnce({ data: { stock: "SBIN", drawn: "mine" }, revision: 7 });
      put.mockRejectedValueOnce(conflict);
      doc.set({ stock: "TCS", drawn: "mine, more" });
      await wait(1000);
      expect(put.mock.lastCall?.[1]).toEqual({ data: { stock: "TCS", drawn: "mine, more" }, revision: 7, force: false });
      expect(doc.snapshot.status).toBe("ready");
    });

    it("is a conflict for any change when the document has no `same`", async () => {
      const doc = await openView();
      get.mockResolvedValueOnce(theirs);
      put.mockRejectedValueOnce(conflict);
      doc.set(mine);
      await wait(1000);
      expect(put).toHaveBeenCalledTimes(1);
      expect(doc.snapshot.status).toBe("conflict");
    });

    it("counts a save whose answer was lost as saved", async () => {
      const doc = await openView();
      put.mockRejectedValueOnce(down).mockRejectedValueOnce(conflict);
      get.mockResolvedValueOnce({ data: mine, revision: 5 });
      doc.set(mine);
      await wait(11_000);
      expect(put).toHaveBeenCalledTimes(2);
      expect(doc.snapshot).toEqual({ status: "ready", value: mine });
      await wait(60_000);
      expect(put).toHaveBeenCalledTimes(2);
      doc.set({ ...mine, drawn: "box" });
      await wait(1000);
      expect(put.mock.calls[2][1].revision).toBe(5);
    });

    it("saves an edit made after a save whose answer was lost", async () => {
      const doc = await openView();
      put.mockRejectedValueOnce(down);
      doc.set(mine);
      await wait(1000);
      put.mockRejectedValueOnce(conflict);
      get.mockResolvedValueOnce({ data: mine, revision: 5 });
      doc.set({ ...mine, drawn: "box" });
      await wait(1000);
      expect(put.mock.calls[2]?.[1]).toEqual({ data: { ...mine, drawn: "box" }, revision: 5, force: false });
      expect(doc.snapshot).toEqual({ status: "ready", value: { ...mine, drawn: "box" } });
    });

    it.each([
      ["unreadable", () => get.mockResolvedValueOnce({ data: { v: 2 }, revision: 7 })],
      ["gone", () => get.mockResolvedValueOnce(null)],
      ["out of reach", () => get.mockRejectedValueOnce(down)],
    ])("never writes over a stored document that is %s", async (_, answer) => {
      const doc = await openView(() => true);
      answer();
      put.mockRejectedValueOnce(conflict);
      doc.set(mine);
      await wait(60_000);
      expect(get).toHaveBeenCalledTimes(2);
      expect(put).toHaveBeenCalledTimes(1);
      expect(doc.snapshot).toEqual({ status: "conflict", value: mine });
    });

    it("is a conflict when the two values cannot be compared", async () => {
      const doc = await openView(() => {
        throw new Error("no chart in it");
      });
      get.mockResolvedValueOnce(theirs);
      put.mockRejectedValueOnce(conflict);
      doc.set(mine);
      await expect(doc.flush()).resolves.toBeUndefined();
      expect(doc.snapshot).toEqual({ status: "conflict", value: mine });
    });

    it("ends in conflict when the second try is refused too", async () => {
      const doc = await openView(sameDrawn);
      get.mockResolvedValue(theirs);
      put.mockRejectedValue(conflict);
      doc.set(mine);
      await wait(60_000);
      expect(put).toHaveBeenCalledTimes(2);
      expect(get).toHaveBeenCalledTimes(2);
      expect(doc.snapshot).toEqual({ status: "conflict", value: mine });
    });

    it.each([
      ["only the stock had changed", theirs],
      ["my own save had arrived", { data: mine, revision: 7 }],
    ])("keeps a change made while it looks at the stored document, when %s", async (_, stored) => {
      const doc = await openView(sameDrawn);
      const answer = slowRead();
      put.mockRejectedValueOnce(conflict);
      doc.set(mine);
      await wait(1000);
      const later = { stock: "TCS", drawn: "later" };
      doc.set(later);
      await wait(5000);
      expect(put).toHaveBeenCalledTimes(1);
      answer(stored);
      await wait(1000);
      expect(put).toHaveBeenCalledTimes(2);
      expect(put.mock.calls[1][1]).toEqual({ data: later, revision: 7, force: false });
      expect(doc.snapshot).toEqual({ status: "ready", value: later });
    });
  });
});

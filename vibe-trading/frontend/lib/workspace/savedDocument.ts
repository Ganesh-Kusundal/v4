import { api, ApiError } from "@/lib/api";

export type SavedStatus = "loading" | "ready" | "conflict" | "unreadable" | "notSaved";

const SAVE_DELAY_MS = 1_000;
const RETRY_MS = 10_000;

/** One JSON document kept on the server, saved with its revision so another tab is never overwritten silently. */
export class SavedDocument<T> {
  private readonly id: string;
  private readonly parse: (raw: unknown) => T | null;
  private readonly fallback: T;
  private readonly same: ((a: T, b: T) => boolean) | undefined;
  private readonly listeners = new Set<() => void>();
  private state: { status: SavedStatus; value: T };
  private revision: number | null = null;
  /** The value last loaded or saved: what the other tab started from too. */
  private base: T | null = null;
  /** Values sent, as JSON, that the server may hold although no answer said so. */
  private readonly unanswered = new Set<string>();
  private dirty = false;
  /** Counts edits, choices and adopted reads, so that a late answer can tell it is out of date. */
  private changes = 0;
  private force = false;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private saving: Promise<void> | null = null;

  /** `same` tells whether another tab's change can be replaced without asking. Left out, every change is a conflict. */
  constructor(id: string, parse: (raw: unknown) => T | null, fallback: T, same?: (a: T, b: T) => boolean) {
    this.id = id;
    this.parse = parse;
    this.fallback = fallback;
    this.same = same;
    this.state = { status: "loading", value: fallback };
    // Never removed: one for the layout, the watchlist and each stock viewed, and a clean one ignores it.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") void this.flush();
    });
  }

  get snapshot(): { status: SavedStatus; value: T } {
    return this.state;
  }

  async load(): Promise<T> {
    // A read that overtakes a save would put the old value back on screen.
    if (this.saving) await this.saving;
    const before = this.changes;
    // Changed before the stored document arrived: never adopt over it, the server decides on the save.
    const changed = () => this.dirty || this.changes !== before;
    let stored;
    try {
      stored = await api.getSavedWorkspace(this.id);
    } catch {
      if (!changed() && this.state.status === "loading") this.schedule(() => void this.load(), RETRY_MS);
      return this.state.value;
    }
    if (!changed()) this.adopt(stored);
    else if (this.state.status === "loading") this.update("ready");
    return this.state.value;
  }

  set(value: T): void {
    this.changes += 1;
    this.dirty = true;
    this.update(this.state.status, value);
    if (!this.blocked()) this.schedule(() => void this.flush(), SAVE_DELAY_MS);
  }

  flush(): Promise<void> {
    if (!this.dirty || this.blocked()) return this.saving ?? Promise.resolve();
    clearTimeout(this.timer);
    this.saving ??= this.save().finally(() => (this.saving = null));
    return this.saving;
  }

  async loadTheirs(): Promise<void> {
    const before = this.changes;
    let stored;
    try {
      stored = await api.getSavedWorkspace(this.id);
    } catch {
      return; // the notice stays, so the person can press again
    }
    if (this.changes !== before) return;
    clearTimeout(this.timer);
    this.dirty = this.force = false;
    this.adopt(stored);
  }

  keepMine(): Promise<void> {
    this.changes += 1;
    this.dirty = this.force = true;
    this.update("ready");
    return this.flush();
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };

  /** Saving would overwrite a stored document the person has not chosen to replace. */
  private blocked(): boolean {
    return this.state.status === "conflict" || this.state.status === "unreadable";
  }

  private adopt(stored: { data: unknown; revision: number } | null): void {
    this.changes += 1;
    const value = stored ? this.read(stored.data) : this.fallback;
    this.settle(stored?.revision ?? null, value);
    if (!stored) return this.update("ready", this.fallback);
    if (value === null) this.update("unreadable", this.fallback);
    else this.update("ready", value);
  }

  private read(data: unknown): T | null {
    try {
      return this.parse(data);
    } catch {
      return null; // A parser that throws cannot read it either.
    }
  }

  /** The server holds `value` at `revision`. */
  private settle(revision: number | null, value: T | null): void {
    this.revision = revision;
    this.base = value;
    this.unanswered.clear();
  }

  /** After a 409: take the stored revision when nothing of another tab's would be lost. False means the person must choose. */
  private async catchUp(): Promise<boolean> {
    const stored = await api.getSavedWorkspace(this.id);
    const theirs = stored ? this.read(stored.data) : null;
    if (!stored || theirs === null) return false;
    const text = JSON.stringify(stored.data);
    const mine = this.unanswered.has(text);
    if (!mine && !(this.same && this.base !== null && this.same(theirs, this.base))) return false;
    this.settle(stored.revision, theirs);
    if (mine) this.dirty = text !== JSON.stringify(this.state.value);
    this.update("ready");
    return true;
  }

  private async save(): Promise<void> {
    let caughtUp = false;
    while (this.dirty && !this.blocked()) {
      this.dirty = false;
      // Sending counts as a change too: a read still running is now older than this value.
      const sent = (this.changes += 1);
      const { value } = this.state;
      try {
        const saved = await api.putSavedWorkspace(this.id, {
          data: value,
          revision: this.revision,
          force: this.force,
        });
        this.settle(saved.revision, value);
        this.force = caughtUp = false;
        this.update("ready");
      } catch (error) {
        this.dirty = true;
        const status = error instanceof ApiError ? error.status : 0;
        if (status !== 413) this.unanswered.add(JSON.stringify(value));
        // Once only: two tabs saving in turn must end in a choice, not a loop.
        if (status === 409 && !caughtUp && (caughtUp = await this.catchUp().catch(() => false))) continue;
        this.update(status === 409 ? "conflict" : "notSaved");
        // A 409 needs a choice. A 413 would only be refused again, unless the value has changed since.
        if (status === 413) {
          if (this.changes !== sent) this.schedule(() => void this.flush(), SAVE_DELAY_MS);
        } else if (status !== 409) this.schedule(() => void this.flush(), RETRY_MS);
        return;
      }
    }
  }

  private schedule(run: () => void, delay: number): void {
    clearTimeout(this.timer);
    this.timer = setTimeout(run, delay);
  }

  private update(status: SavedStatus, value: T = this.state.value): void {
    if (status === this.state.status && value === this.state.value) return;
    this.state = { status, value };
    this.listeners.forEach((listener) => listener());
  }
}

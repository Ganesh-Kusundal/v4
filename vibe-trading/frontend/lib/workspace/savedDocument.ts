import { api, ApiError } from "@/lib/api";

export type SavedStatus = "loading" | "ready" | "conflict" | "unreadable" | "notSaved";

const SAVE_DELAY_MS = 1_000;
const RETRY_MS = 10_000;

/** One JSON document kept on the server, saved with its revision so another tab is never overwritten silently. */
export class SavedDocument<T> {
  private readonly id: string;
  private readonly parse: (raw: unknown) => T | null;
  private readonly fallback: T;
  private readonly listeners = new Set<() => void>();
  private state: { status: SavedStatus; value: T };
  private revision: number | null = null;
  private dirty = false;
  private edits = 0;
  private force = false;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private saving: Promise<void> | null = null;

  constructor(id: string, parse: (raw: unknown) => T | null, fallback: T) {
    this.id = id;
    this.parse = parse;
    this.fallback = fallback;
    this.state = { status: "loading", value: fallback };
    // Never removed: a page holds a handful of documents, and a clean one ignores it.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") void this.flush();
    });
  }

  get snapshot(): { status: SavedStatus; value: T } {
    return this.state;
  }

  async load(): Promise<T> {
    const before = this.edits;
    // Changed before the stored document arrived: never adopt over it, the server decides on the save.
    const changed = () => this.dirty || this.edits !== before;
    try {
      const stored = await api.getSavedWorkspace(this.id);
      if (!changed()) this.adopt(stored);
    } catch {
      if (!changed()) {
        this.update("notSaved");
        this.schedule(() => void this.load(), RETRY_MS);
      }
    }
    if (this.state.status === "loading") this.update("ready");
    return this.state.value;
  }

  set(value: T): void {
    this.edits += 1;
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
    let stored;
    try {
      stored = await api.getSavedWorkspace(this.id);
    } catch {
      return; // the notice stays, so the person can press again
    }
    clearTimeout(this.timer);
    this.dirty = this.force = false;
    this.adopt(stored);
  }

  keepMine(): Promise<void> {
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
    this.revision = stored?.revision ?? null;
    const value = stored ? this.parse(stored.data) : this.fallback;
    this.update(value === null ? "unreadable" : "ready", value ?? this.fallback);
  }

  private async save(): Promise<void> {
    while (this.dirty && !this.blocked()) {
      this.dirty = false;
      try {
        const saved = await api.putSavedWorkspace(this.id, {
          data: this.state.value,
          revision: this.revision,
          force: this.force,
        });
        this.revision = saved.revision;
        this.force = false;
        this.update("ready");
      } catch (error) {
        this.dirty = true;
        const status = error instanceof ApiError ? error.status : 0;
        this.update(status === 409 ? "conflict" : "notSaved");
        // A 409 needs a choice and a 413 would only be refused again.
        if (status !== 409 && status !== 413) this.schedule(() => void this.flush(), RETRY_MS);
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

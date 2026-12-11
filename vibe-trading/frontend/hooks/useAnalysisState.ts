import { useCallback, useSyncExternalStore, type Dispatch, type SetStateAction } from "react";

/**
 * Tab-local view drafts, in memory only (W4E T5). Server results are never
 * written to browser storage: a reload re-fetches from the server instead
 * of restoring a stale `vibe-analysis-v1:*` payload.
 */
const drafts = new Map<string, unknown>();
const listeners = new Map<string, Set<() => void>>();

/** Forget a draft when explicitly starting over. */
export function clearAnalysisState(key: string): void {
  drafts.delete(key);
  listeners.get(key)?.forEach((listener) => listener());
}

export function useAnalysisState<T extends object>(key: string, initial: T): [T, Dispatch<SetStateAction<T>>] {
  if (!drafts.has(key)) {
    drafts.set(key, initial);
  }
  const subscribe = useCallback((listener: () => void) => {
    const group = listeners.get(key) ?? new Set();
    listeners.set(key, group);
    group.add(listener);
    return () => { group.delete(listener); };
  }, [key]);
  const getSnapshot = useCallback(() => drafts.get(key) as T, [key]);
  const value = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const setValue = useCallback<Dispatch<SetStateAction<T>>>((update) => {
    const previous = drafts.get(key) as T;
    const next = typeof update === "function" ? (update as (v: T) => T)(previous) : update;
    drafts.set(key, next);
    listeners.get(key)?.forEach((listener) => listener());
  }, [key]);
  return [value, setValue];
}

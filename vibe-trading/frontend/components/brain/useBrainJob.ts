import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { BrainJob, BrainJobKind } from "@/lib/brain";

const POLL_MS = 2000;

export type TrackedJob = Pick<BrainJob, "job_id" | "kind" | "run_id" | "state">;

/**
 * Posts brain jobs and follows the one in flight: polls it every 2 s until it is done or failed,
 * then hands it to `onSettled`. One job at a time; a newer track, `leaveRun` or unmount makes
 * every older response stale.
 */
export function useBrainJob(onSettled: (job: BrainJob) => void, fallback: string) {
  const [job, setJob] = useState<TrackedJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const token = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const current = useRef<TrackedJob | null>(null);
  const settled = useRef(onSettled);
  useEffect(() => { settled.current = onSettled; });

  const halt = () => {
    token.current += 1;
    clearTimeout(timer.current);
    current.current = null;
  };
  useEffect(() => halt, []);

  const message = useCallback((err: unknown) => (err instanceof Error ? err.message : fallback), [fallback]);

  const track = useCallback((start: TrackedJob) => {
    if (current.current?.job_id === start.job_id) return; // already following it
    halt();
    const mine = token.current;
    current.current = start;
    setJob(start);
    const tick = async () => {
      try {
        const next = await api.getBrainJob(start.job_id);
        if (token.current !== mine) return;
        if (next.state === "done" || next.state === "failed") {
          current.current = null;
          setJob(null);
          if (next.state === "failed") setError(next.error ?? fallback);
          settled.current(next);
          return;
        }
        setJob(next);
        timer.current = setTimeout(() => void tick(), POLL_MS);
      } catch (err) {
        if (token.current !== mine) return;
        // shortcut: a failed poll stops following; Refresh finds the job again via the run's job list.
        current.current = null;
        setJob(null);
        setError(message(err));
      }
    };
    void tick();
  }, [fallback, message]);

  const submit = useCallback(async (kind: BrainJobKind, runId: string | null, payload: Record<string, unknown> = {}) => {
    if (current.current) return; // one job at a time: a second click before the POST answers is dropped
    setError(null);
    // Claim the slot synchronously, before the POST answers: the actions lock at once (no double
    // submit), and unmount or leaving the run voids the answer too.
    halt();
    const mine = token.current;
    const claim: TrackedJob = { job_id: "", kind, run_id: runId, state: "pending" };
    current.current = claim;
    setJob(claim);
    try {
      const { job_id } = await api.postBrainJob(kind, runId, payload);
      if (token.current === mine) track({ job_id, kind, run_id: runId, state: "pending" });
    } catch (err) {
      if (token.current !== mine) return;
      current.current = null;
      setJob(null);
      setError(message(err));
    }
  }, [message, track]);

  /** The user opened another run: stop following a job of the old run (a start_run job has none). */
  const leaveRun = useCallback(() => {
    if (current.current?.run_id == null) return;
    halt();
    setJob(null);
  }, []);

  return { job, error, setError, submit, track, leaveRun };
}

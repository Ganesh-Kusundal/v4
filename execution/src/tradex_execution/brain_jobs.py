"""The brain ledger's job queue: manual mode's buttons write rows, a worker runs them.

Mixed into :class:`~tradex_execution.brain_ledger.BrainLedger`, which owns the
connection. A job carries only its inputs; what it computes lands in the ledger's
other tables, and the job row keeps only its state and, on failure, the error.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

#: Kind -> the payload keys it may take; all of them, except ``start_run``, which needs
#: only :data:`_START_RUN_NEEDS` (its values are checked again when the job runs). No
#: ``capital`` or ``max_drawdown``: those rails are the owner's (code and CLI), not a
#: browser's, so a job's run always has the defaults.
JOB_INPUTS: Mapping[str, frozenset[str]] = {
    "start_run": frozenset({
        "strategy_id", "proposer", "symbols", "start", "end", "timeframe", "train_days",
        "slice_days", "holdout_days", "min_round_trips", "max_proposals",
    }),
    "run_slice": frozenset(),
    "test_proposal": frozenset({"proposal_id"}),
    "final_validate": frozenset(),
}
JOB_STATES = frozenset({"pending", "running", "done", "failed"})
_START_RUN_NEEDS = frozenset({"strategy_id", "symbols", "start", "end"})


def _check_start_run(payload: Mapping[str, Any]) -> None:
    """The ``start_run`` values a route can refuse up front (422, not 202 then a failed job)."""
    symbols = payload["symbols"]
    if not isinstance(symbols, list) or not symbols or not all(
        isinstance(x, str) and x for x in symbols
    ):
        raise ValueError(f"start_run: symbols must be a non-empty list of names, got {symbols!r}")
    strategy_id = payload["strategy_id"]
    if not isinstance(strategy_id, str) or not strategy_id:
        raise ValueError(f"start_run: strategy_id must be a name, got {strategy_id!r}")
    for key in ("start", "end"):
        try:
            date.fromisoformat(payload[key])
        except (TypeError, ValueError):
            raise ValueError(
                f"start_run: {key} must be an ISO date, got {payload[key]!r}") from None
    for key in ("train_days", "slice_days", "holdout_days", "min_round_trips", "max_proposals"):
        value = payload.get(key, 1)
        if type(value) is not int or value < (1 if key.endswith("_days") else 0):
            raise ValueError(f"start_run: {key} must be a whole number, got {value!r}")

_DDL = """
CREATE TABLE IF NOT EXISTS brain_job (
    job_id      TEXT PRIMARY KEY,
    seq         INTEGER NOT NULL UNIQUE,
    run_id      TEXT REFERENCES brain_run(run_id),
    kind        TEXT NOT NULL,
    payload     TEXT NOT NULL,
    state       TEXT NOT NULL,
    error       TEXT,
    created_at  TEXT NOT NULL,
    finished_at TEXT
);
"""


@dataclass(frozen=True)
class Job:
    job_id: str
    kind: str
    run_id: str | None
    payload: Mapping[str, Any]
    state: str
    error: str | None
    created_at: str
    finished_at: str | None


def _job(row: sqlite3.Row) -> Job:
    return Job(row["job_id"], row["kind"], row["run_id"], json.loads(row["payload"]),
               row["state"], row["error"], row["created_at"], row["finished_at"])


class JobQueue:
    """``brain_job`` over the ledger's connection (``_conn``, ``_tx``)."""

    _conn: sqlite3.Connection
    _tx: Callable[[], AbstractContextManager[sqlite3.Connection]]

    def _create_jobs(self) -> None:
        columns = {r["name"]: r for r in self._conn.execute("PRAGMA table_info(brain_job)")}
        if columns and ("error" not in columns or columns["run_id"]["notnull"]):
            # The first schema: run_id NOT NULL, no seq or error. It never held a row.
            if self._conn.execute("SELECT COUNT(*) FROM brain_job").fetchone()[0]:
                raise RuntimeError("brain_job has the old schema and rows; migrate it by hand")
            self._conn.execute("DROP TABLE brain_job")
        self._conn.executescript(_DDL)

    def enqueue(self, kind: str, run_id: str | None, payload: Mapping[str, Any]) -> str:
        """A pending job; *payload* is its inputs only."""
        if kind not in JOB_INPUTS:
            raise ValueError(f"job kind {kind!r} is not one of {sorted(JOB_INPUTS)}")
        if (run_id is None) != (kind == "start_run"):
            raise ValueError(f"{kind}: {'takes no' if kind == 'start_run' else 'needs a'} run_id")
        wanted, keys = JOB_INPUTS[kind], set(payload)
        required = _START_RUN_NEEDS if kind == "start_run" else wanted
        if not required <= keys <= wanted:
            raise ValueError(f"{kind}: payload keys {sorted(keys)}; it needs {sorted(required)} "
                             f"and takes only {sorted(wanted)}")
        if kind == "start_run":
            _check_start_run(payload)
        with self._tx() as conn:
            seq = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM brain_job").fetchone()[0]
            conn.execute(
                "INSERT INTO brain_job (job_id, seq, run_id, kind, payload, state, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                (f"job{seq}", seq, run_id, kind, json.dumps(dict(payload), sort_keys=True),
                 datetime.now(UTC).isoformat()),
            )
        return f"job{seq}"

    def claim_next(self) -> Job | None:
        """The oldest pending job, now ``running``; one statement, so two workers
        never claim the same row."""
        with self._tx() as conn:
            row = conn.execute(
                "UPDATE brain_job SET state = 'running' WHERE job_id = ("
                "SELECT job_id FROM brain_job WHERE state = 'pending' ORDER BY seq LIMIT 1"
                ") RETURNING *"
            ).fetchone()
        return _job(row) if row else None

    def finish(self, job_id: str, *, error: str | None, run_id: str | None = None) -> None:
        """``done``, or ``failed`` with *error*; *run_id* names the run a ``start_run`` made."""
        with self._tx() as conn:
            conn.execute(
                "UPDATE brain_job SET state = ?, error = ?, finished_at = ?, "
                "run_id = COALESCE(?, run_id) WHERE job_id = ?",
                ("done" if error is None else "failed", error, datetime.now(UTC).isoformat(),
                 run_id, job_id),
            )

    def fail_running(self, error: str) -> list[str]:
        """Fail every ``running`` job with *error*; the ids. For a worker that starts up.

        Safe only because ``tradex-brain worker`` holds an exclusive lock on the ledger
        file for its lifetime: no other worker can be mid-job when this runs.
        """
        with self._tx() as conn:
            rows = conn.execute(
                "UPDATE brain_job SET state = 'failed', error = ?, finished_at = ? "
                "WHERE state = 'running' RETURNING job_id",
                (error, datetime.now(UTC).isoformat()),
            ).fetchall()
        return sorted(row["job_id"] for row in rows)

    def get_job(self, job_id: str) -> Job | None:
        row = self._conn.execute("SELECT * FROM brain_job WHERE job_id = ?", (job_id,)).fetchone()
        return _job(row) if row else None

    def jobs(self, run_id: str | None) -> list[Job]:
        """The run's jobs in the order they were queued (``None``: the unbound ones)."""
        rows: Iterator[sqlite3.Row] = self._conn.execute(
            "SELECT * FROM brain_job WHERE run_id IS ? ORDER BY seq", (run_id,)
        )
        return [_job(row) for row in rows]

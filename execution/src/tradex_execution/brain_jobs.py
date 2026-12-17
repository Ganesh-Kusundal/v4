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
from datetime import UTC, datetime
from typing import Any

#: Kind -> the payload keys it takes (``None``: checked when the job runs).
JOB_INPUTS: Mapping[str, frozenset[str] | None] = {
    "start_run": None,
    "run_slice": frozenset(),
    "test_proposal": frozenset({"proposal_id"}),
    "final_validate": frozenset(),
}
JOB_STATES = frozenset({"pending", "running", "done", "failed"})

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
        wanted = JOB_INPUTS[kind]
        if wanted is not None and set(payload) != wanted:
            raise ValueError(f"{kind}: payload keys {sorted(payload)}, expected {sorted(wanted)}")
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

    def finish(self, job_id: str, *, error: str | None) -> None:
        """``done``, or ``failed`` with *error*."""
        with self._tx() as conn:
            conn.execute(
                "UPDATE brain_job SET state = ?, error = ?, finished_at = ? WHERE job_id = ?",
                ("done" if error is None else "failed", error, datetime.now(UTC).isoformat(),
                 job_id),
            )

    def get_job(self, job_id: str) -> Job | None:
        row = self._conn.execute("SELECT * FROM brain_job WHERE job_id = ?", (job_id,)).fetchone()
        return _job(row) if row else None

    def jobs(self, run_id: str | None) -> list[Job]:
        """The run's jobs in the order they were queued (``None``: the unbound ones)."""
        rows: Iterator[sqlite3.Row] = self._conn.execute(
            "SELECT * FROM brain_job WHERE run_id IS ? ORDER BY seq", (run_id,)
        )
        return [_job(row) for row in rows]

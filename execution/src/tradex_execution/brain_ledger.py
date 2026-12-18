"""The strategy brain's ledger: every run, slice, proposal, trial and version, in SQLite.

Storage only; the loop that writes it is ``tradex_replay.brain``. The tables sit
in the brain's own SQLite file beside the validation reports. JSON is stored as
text (money in scorecards as floats, the convention of ``Diagnostics.to_dict``).

Ids are derived from sequence and content, never from the clock, so two runs
with the same inputs write the same rows; the only wall-clock columns are a
run's ``created_at``, ``finished_at`` and ``wall_seconds`` (and the job rows').
Sequence numbers are read inside the write transaction that uses them, so two
processes on one file cannot mint the same id.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from tradex_domain.rule_set import RuleSet

from tradex_execution._sqlite import configure_sqlite
from tradex_execution.brain_jobs import Job, JobQueue

RUN_STATES = frozenset({"running", "out", "finished", "validated", "failed"})
PROPOSAL_STATUSES = frozenset(
    {"proposed", "invalid", "repeated", "tested", "adopted", "rejected", "discarded"}
)

__all__ = ["PROPOSAL_STATUSES", "RUN_STATES", "BrainLedger", "HoldoutAlreadyUsed", "Job"]


class HoldoutAlreadyUsed(RuntimeError):
    """The run's holdout was already read; it is read once."""


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, sort_keys=True, default=str)


def _load(text: str | None) -> Any:
    return None if text is None else json.loads(text)


class BrainLedger(JobQueue):
    """The ``brain_*`` tables in *path* (``":memory:"`` for an ephemeral ledger)."""

    _DDL = """
    CREATE TABLE IF NOT EXISTS brain_run (
        run_id        TEXT PRIMARY KEY,
        seq           INTEGER NOT NULL UNIQUE,
        state         TEXT    NOT NULL,
        config        TEXT    NOT NULL,
        rule_set      TEXT    NOT NULL,
        holdout_used  INTEGER NOT NULL DEFAULT 0,
        created_at    TEXT    NOT NULL,
        started       REAL    NOT NULL,
        finished_at   TEXT,
        wall_seconds  REAL,
        error         TEXT
    );
    CREATE TABLE IF NOT EXISTS brain_version (
        run_id        TEXT    NOT NULL REFERENCES brain_run(run_id),
        version       INTEGER NOT NULL,
        rule_set      TEXT    NOT NULL,
        rule_hash     TEXT    NOT NULL,
        from_proposal TEXT,
        PRIMARY KEY (run_id, version)
    );
    CREATE TABLE IF NOT EXISTS brain_cycle (
        cycle_id      TEXT PRIMARY KEY,
        run_id        TEXT    NOT NULL REFERENCES brain_run(run_id),
        idx           INTEGER NOT NULL,
        window_start  TEXT    NOT NULL,
        window_end    TEXT    NOT NULL,
        version       INTEGER NOT NULL,
        scorecard     TEXT    NOT NULL,
        diagnostics   TEXT    NOT NULL,
        equity_end    REAL    NOT NULL,
        equity_peak   REAL    NOT NULL,
        drawdown      REAL    NOT NULL,
        UNIQUE (run_id, idx)
    );
    CREATE TABLE IF NOT EXISTS brain_proposal (
        proposal_id   TEXT PRIMARY KEY,
        cycle_id      TEXT    NOT NULL REFERENCES brain_cycle(cycle_id),
        seq           INTEGER NOT NULL,
        source        TEXT    NOT NULL,
        prompt        TEXT    NOT NULL,
        reply         TEXT    NOT NULL,
        diagnosis     TEXT    NOT NULL,
        hypothesis    TEXT    NOT NULL,
        diff          TEXT,
        rule_hash     TEXT,
        status        TEXT    NOT NULL,
        reason        TEXT    NOT NULL
    );
    CREATE TABLE IF NOT EXISTS brain_trial (
        proposal_id      TEXT PRIMARY KEY REFERENCES brain_proposal(proposal_id),
        scorecard        TEXT NOT NULL,
        stress_scorecard TEXT NOT NULL,
        sharpe           REAL NOT NULL
    );
    """

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        configure_sqlite(self._conn)
        self._conn.executescript(self._DDL)
        if "error" not in {r["name"] for r in self._conn.execute("PRAGMA table_info(brain_run)")}:
            self._conn.execute("ALTER TABLE brain_run ADD COLUMN error TEXT")  # pre-Task-9 files
        self._create_jobs()
        self._conn.commit()
        self._lock = threading.Lock()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction, holding the file's write lock from its first read."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.rollback()
                raise
            self._conn.commit()

    def _write(self, sql: str, args: tuple[Any, ...]) -> sqlite3.Cursor:
        with self._tx() as conn:
            return conn.execute(sql, args)

    def _rows(self, sql: str, args: tuple[Any, ...]) -> list[sqlite3.Row]:
        return self._conn.execute(sql, args).fetchall()

    # ------------------------------------------------------------------ writes

    def create_run(self, config: Mapping[str, Any], rule_set: RuleSet) -> str:
        """A new ``running`` run with *rule_set* as version 1."""
        body = _json(config) or ""
        digest = hashlib.sha256(f"{body}|{rule_set.rule_hash}".encode()).hexdigest()[:8]
        with self._tx() as conn:
            seq = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM brain_run").fetchone()[0]
            run_id = f"run{seq}-{digest}"
            conn.execute(
                "INSERT INTO brain_run (run_id, seq, state, config, rule_set, created_at, started) "
                "VALUES (?, ?, 'running', ?, ?, ?, ?)",
                (run_id, seq, body, _json(rule_set.to_dict()),
                 datetime.now(UTC).isoformat(), time.time()),
            )
            conn.execute(
                "INSERT INTO brain_version (run_id, version, rule_set, rule_hash, from_proposal) "
                "VALUES (?, ?, ?, ?, NULL)",
                (run_id, rule_set.version, _json(rule_set.to_dict()), rule_set.rule_hash),
            )
        return run_id

    def record_cycle(
        self,
        run_id: str,
        index: int,
        window: tuple[date, date],
        version: int,
        scorecard: Mapping[str, Any],
        diagnostics: Mapping[str, Any],
        *,
        equity_end: float,
        equity_peak: float,
        drawdown: float,
    ) -> str:
        """The version in force's result on slice *index*: the reported performance."""
        cycle_id = f"{run_id}/c{index}"
        self._write(
            "INSERT INTO brain_cycle (cycle_id, run_id, idx, window_start, window_end, version, "
            "scorecard, diagnostics, equity_end, equity_peak, drawdown) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cycle_id, run_id, index, window[0].isoformat(), window[1].isoformat(), version,
             _json(scorecard), _json(diagnostics), equity_end, equity_peak, drawdown),
        )
        return cycle_id

    def record_proposal(
        self,
        cycle_id: str,
        *,
        source: str,
        prompt: str,
        reply: str,
        diagnosis: str,
        hypothesis: str,
        diff: Mapping[str, Any] | None,
        status: str,
        reason: str,
        rule_hash: str | None = None,
    ) -> str:
        """One proposal as received; *rule_hash* is the rule set it would produce, if valid."""
        _check(status, PROPOSAL_STATUSES, "proposal status")
        with self._tx() as conn:
            seq = conn.execute(
                "SELECT COUNT(*) FROM brain_proposal WHERE cycle_id = ?", (cycle_id,)
            ).fetchone()[0]
            proposal_id = f"{cycle_id}/p{seq}"
            conn.execute(
                "INSERT INTO brain_proposal (proposal_id, cycle_id, seq, source, prompt, reply, "
                "diagnosis, hypothesis, diff, rule_hash, status, reason) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (proposal_id, cycle_id, seq, source, prompt, reply, diagnosis, hypothesis,
                 _json(None if diff is None else dict(diff)), rule_hash, status, reason),
            )
        return proposal_id

    def set_proposal_status(self, proposal_id: str, status: str, reason: str) -> None:
        _check(status, PROPOSAL_STATUSES, "proposal status")
        self._write(
            "UPDATE brain_proposal SET status = ?, reason = ? WHERE proposal_id = ?",
            (status, reason, proposal_id),
        )

    def discard_proposal(self, proposal_id: str) -> None:
        """A person's "discard": only a ``proposed`` (untested) proposal; computes nothing."""
        cursor = self._write(
            "UPDATE brain_proposal SET status = 'discarded', reason = 'discarded by a person' "
            "WHERE proposal_id = ? AND status = 'proposed'",
            (proposal_id,),
        )
        if cursor.rowcount == 0:
            row = self._rows("SELECT status FROM brain_proposal WHERE proposal_id = ?",
                             (proposal_id,))
            if not row:
                raise KeyError(proposal_id)
            raise ValueError(f"proposal {proposal_id} is {row[0]['status']}; only a proposed "
                             "one can be discarded")

    def record_test(
        self,
        proposal_id: str,
        scorecard: Mapping[str, Any],
        sharpe: float,
        *,
        stress_scorecard: Mapping[str, Any],
    ) -> None:
        """A candidate run on its slice: one trial, at 1x and 2x costs."""
        self._write(
            "INSERT INTO brain_trial (proposal_id, scorecard, stress_scorecard, sharpe) "
            "VALUES (?, ?, ?, ?)",
            (proposal_id, _json(scorecard), _json(stress_scorecard), float(sharpe)),
        )

    def record_tested(
        self,
        proposal_id: str,
        scorecard: Mapping[str, Any],
        sharpe: float,
        *,
        stress_scorecard: Mapping[str, Any],
    ) -> None:
        """The trial and the ``proposed -> tested`` move in one transaction: both or
        neither, and only for a proposal that is still ``proposed``."""
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO brain_trial (proposal_id, scorecard, stress_scorecard, sharpe) "
                "VALUES (?, ?, ?, ?)",
                (proposal_id, _json(scorecard), _json(stress_scorecard), float(sharpe)),
            )
            moved = conn.execute(
                "UPDATE brain_proposal SET status = 'tested', reason = '' "
                "WHERE proposal_id = ? AND status = 'proposed'", (proposal_id,),
            ).rowcount
            if moved == 0:
                raise ValueError(f"proposal {proposal_id} is not proposed; no trial recorded")

    def adopt(self, run_id: str, rule_set: RuleSet, from_proposal: str | None) -> None:
        """Make *rule_set* the next version in force; it must be the next version number."""
        self.decide(run_id, {}, rule_set, from_proposal)

    def decide(
        self,
        run_id: str,
        statuses: Mapping[str, tuple[str, str]],
        adopted: RuleSet | None = None,
        from_proposal: str | None = None,
    ) -> None:
        """One slice's decision in one transaction: each proposal's ``(status, reason)``
        and, if any, the version adopted (which must follow the one in force)."""
        for status, _ in statuses.values():
            _check(status, PROPOSAL_STATUSES, "proposal status")
        with self._tx() as conn:
            if adopted is not None:
                current = conn.execute(
                    "SELECT MAX(version) FROM brain_version WHERE run_id = ?", (run_id,)
                ).fetchone()[0]
                if current is None or adopted.version != current + 1:
                    raise ValueError(
                        f"run {run_id}: version {adopted.version} does not follow {current}")
                conn.execute(
                    "INSERT INTO brain_version (run_id, version, rule_set, rule_hash, "
                    "from_proposal) VALUES (?, ?, ?, ?, ?)",
                    (run_id, adopted.version, _json(adopted.to_dict()), adopted.rule_hash,
                     from_proposal),
                )
            for proposal_id, (status, reason) in statuses.items():
                conn.execute("UPDATE brain_proposal SET status = ?, reason = ? "
                             "WHERE proposal_id = ?", (status, reason, proposal_id))

    def set_state(self, run_id: str, state: str, *, error: str | None = None) -> None:
        """Any state but ``running`` also stamps the finish and the wall time so far;
        *error* is kept with a ``failed`` run."""
        _check(state, RUN_STATES, "run state")
        if state == "running":
            self._write("UPDATE brain_run SET state = ? WHERE run_id = ?", (state, run_id))
            return
        self._write(
            "UPDATE brain_run SET state = ?, error = ?, finished_at = ?, "
            "wall_seconds = ? - started WHERE run_id = ?",
            (state, error, datetime.now(UTC).isoformat(), time.time(), run_id),
        )

    def mark_holdout_used(self, run_id: str) -> None:
        """Claim the holdout; raises ``HoldoutAlreadyUsed`` if it was claimed before."""
        cursor = self._write(
            "UPDATE brain_run SET holdout_used = 1 WHERE run_id = ? AND holdout_used = 0",
            (run_id,),
        )
        if cursor.rowcount == 0:
            if self.get_run(run_id) is None:
                raise KeyError(run_id)
            raise HoldoutAlreadyUsed(f"run {run_id}: the holdout was already read")

    # ------------------------------------------------------------------- reads

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """``run_id, state, config, rule_set (the seed, as a dict), holdout_used,
        created_at, finished_at, wall_seconds, error``, or ``None``."""
        rows = self._rows("SELECT * FROM brain_run WHERE run_id = ?", (run_id,))
        return _run(rows[0]) if rows else None

    def list_runs(self) -> list[dict[str, Any]]:
        """Every run, oldest first, shaped as :meth:`get_run`."""
        return [_run(row) for row in self._rows("SELECT * FROM brain_run ORDER BY seq", ())]

    def versions(self, run_id: str) -> list[RuleSet]:
        """The run's rule sets in force, version 1 first; the last is in force now."""
        rows = self._rows(
            "SELECT rule_set FROM brain_version WHERE run_id = ? ORDER BY version", (run_id,)
        )
        return [RuleSet.from_dict(json.loads(row["rule_set"])) for row in rows]

    def cycles(self, run_id: str) -> list[dict[str, Any]]:
        """``cycle_id, index, window (date, date), version, scorecard, diagnostics,
        equity_end, equity_peak, drawdown``, in slice order."""
        rows = self._rows("SELECT * FROM brain_cycle WHERE run_id = ? ORDER BY idx", (run_id,))
        return [
            {
                "cycle_id": row["cycle_id"],
                "index": row["idx"],
                "window": (date.fromisoformat(row["window_start"]),
                           date.fromisoformat(row["window_end"])),
                "version": row["version"],
                "scorecard": json.loads(row["scorecard"]),
                "diagnostics": json.loads(row["diagnostics"]),
                "equity_end": row["equity_end"],
                "equity_peak": row["equity_peak"],
                "drawdown": row["drawdown"],
            }
            for row in rows
        ]

    def proposals(self, run_id: str) -> list[dict[str, Any]]:
        """Every proposal of the run in cycle then arrival order, with its ``trial``
        (``scorecard, stress_scorecard, sharpe``) or ``None`` if it was not run."""
        rows = self._rows(
            "SELECT p.*, t.scorecard AS t_card, t.stress_scorecard AS t_stress, t.sharpe "
            "FROM brain_proposal p JOIN brain_cycle c ON c.cycle_id = p.cycle_id "
            "LEFT JOIN brain_trial t ON t.proposal_id = p.proposal_id "
            "WHERE c.run_id = ? ORDER BY c.idx, p.seq",
            (run_id,),
        )
        keys = ("proposal_id", "cycle_id", "source", "prompt", "reply", "diagnosis",
                "hypothesis", "rule_hash", "status", "reason")
        return [
            {
                **{k: row[k] for k in keys},
                "diff": _load(row["diff"]),
                "trial": None if row["t_card"] is None else {
                    "scorecard": json.loads(row["t_card"]),
                    "stress_scorecard": json.loads(row["t_stress"]),
                    "sharpe": row["sharpe"],
                },
            }
            for row in rows
        ]

    def tried(self, run_id: str) -> list[dict[str, Any]]:
        """Every rule set this run has produced: the seed, then each valid proposal.

        ``cycle (None for the seed), rule_hash, diff, status, reason, net_pnl`` (the
        candidate's 1x net P&L when it was run, else ``None``).
        """
        seed = self.versions(run_id)[0]
        out: list[dict[str, Any]] = [{
            "cycle": None, "rule_hash": seed.rule_hash, "diff": None, "status": "seed",
            "reason": "", "net_pnl": None,
        }]
        index = {c["cycle_id"]: c["index"] for c in self.cycles(run_id)}
        for p in self.proposals(run_id):
            if p["rule_hash"] is None:
                continue
            out.append({
                "cycle": index[p["cycle_id"]], "rule_hash": p["rule_hash"], "diff": p["diff"],
                "status": p["status"], "reason": p["reason"],
                "net_pnl": p["trial"]["scorecard"].get("net_pnl") if p["trial"] else None,
            })
        return out

    def trial_sharpes(self, run_id: str) -> list[float]:
        """One Sharpe per candidate actually run, in the order they ran."""
        rows = self._rows(
            "SELECT t.sharpe FROM brain_trial t "
            "JOIN brain_proposal p ON p.proposal_id = t.proposal_id "
            "JOIN brain_cycle c ON c.cycle_id = p.cycle_id "
            "WHERE c.run_id = ? ORDER BY c.idx, p.seq",
            (run_id,),
        )
        return [row["sharpe"] for row in rows]

    def close(self) -> None:
        self._conn.close()


def _check(value: str, allowed: frozenset[str], what: str) -> None:
    if value not in allowed:
        raise ValueError(f"{what} {value!r} is not one of {sorted(allowed)}")


def _run(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "run_id": row["run_id"],
        "state": row["state"],
        "config": json.loads(row["config"]),
        "rule_set": json.loads(row["rule_set"]),
        "holdout_used": bool(row["holdout_used"]),
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
        "wall_seconds": row["wall_seconds"],
        "error": row["error"],
    }

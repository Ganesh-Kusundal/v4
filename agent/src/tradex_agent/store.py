"""SQLite-backed agent session store with a replayable event log.

The agent used to keep a conversation only for the lifetime of one HTTP
request, so a reload lost the transcript and a dropped SSE connection could
never resume. This store is the fix: sessions, messages, tool calls, backtest
runs and — crucially — every streamed event, each with a monotonic id, so a
client that reconnects with ``Last-Event-ID`` gets exactly what it missed.

Operational timestamps are stored as ISO-8601 UTC. They are not market data:
bar timestamps never pass through here (the tools serialize their own IST
values inside ``result_json``), so the datalake's IST rule is untouched.

One connection guarded by one lock. The SSE route runs ``run_turn`` on a worker
thread while the request handler reads the same store, so the connection cannot
be used concurrently without serialising it; SQLite's own connection lock is
not enough once ``check_same_thread=False`` is in play.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tradex_agent.events import Event, event_from_stored

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_tool_calls (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    tool_name TEXT NOT NULL,
    args_json TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT,
    error TEXT,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    call_id TEXT,
    args_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_reports (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    run_ids_json TEXT NOT NULL,
    markdown TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_entities (
    kind TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    revision INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (kind, entity_id)
);

CREATE TABLE IF NOT EXISTS agent_provider_keys (
    provider TEXT PRIMARY KEY,
    api_key TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_messages_session ON agent_messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_agent_tool_calls_session ON agent_tool_calls(session_id, started_at);
CREATE INDEX IF NOT EXISTS idx_agent_runs_session ON agent_runs(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_events_session ON agent_events(session_id, id);
CREATE INDEX IF NOT EXISTS idx_agent_reports_session ON agent_reports(session_id, created_at);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _dumps(value: Any) -> str:
    return json.dumps(value, default=str)


def _loads(raw: str | None) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


class EntityConflict(RuntimeError):
    """A revision-checked entity write lost against a newer stored revision."""

    def __init__(self, kind: str, entity_id: str, stored_revision: int) -> None:
        super().__init__(f"{kind}/{entity_id} is at revision {stored_revision}")
        self.kind = kind
        self.entity_id = entity_id
        self.stored_revision = stored_revision


def default_db_path() -> Path:
    """``TRADEX_AGENT_DB`` or ``<runtime>/agent_sessions.db``.

    ``runtime/`` is the same cwd-independent root broker tokens and the
    workspace blob use, so the agent transcript lands beside the rest of the
    operational state instead of wherever the server happened to be launched.
    """
    override = os.environ.get("TRADEX_AGENT_DB")
    if override:
        return Path(override)
    from tradex_domain.paths import default_runtime_dir

    return default_runtime_dir() / "agent_sessions.db"


class AgentStore:
    """Durable sessions, tool calls, runs and a replayable event log."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        # The file now holds provider API keys: owner-only. shortcut: plaintext at
        # rest (no OS keychain/encryption), upgrade if the runtime dir is ever shared.
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            log.warning(
                "could not restrict %s to owner-only; it holds provider API keys",
                self.path,
                exc_info=True,
            )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # -- sessions ---------------------------------------------------------
    def create_session(self, title: str = "") -> str:
        session_id = uuid.uuid4().hex
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO agent_sessions (id, title, created_at, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (session_id, str(title or ""), now, now),
            )
            self._conn.commit()
        return session_id

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT s.*, (SELECT COUNT(*) FROM agent_messages m WHERE m.session_id = s.id)
                    AS message_count
                FROM agent_sessions s
                ORDER BY s.updated_at DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_session(self, session_id: str) -> bool:
        """Delete a session; messages, calls, runs, events and reports cascade."""
        with self._lock:
            cursor = self._conn.execute("DELETE FROM agent_sessions WHERE id = ?", (session_id,))
            self._conn.commit()
        return cursor.rowcount > 0

    def rename_session(self, session_id: str, title: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE agent_sessions SET title = ?, updated_at = ? WHERE id = ?",
                (title, _now(), session_id),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    def title_if_empty(self, session_id: str, title: str) -> None:
        """Auto-title: only ever fills a blank title, so a user's name is never overwritten."""
        with self._lock:
            self._conn.execute(
                "UPDATE agent_sessions SET title = ? WHERE id = ? AND title = ''",
                (title, session_id),
            )
            self._conn.commit()

    # -- provider keys ----------------------------------------------------
    def set_provider_key(self, provider: str, api_key: str | None) -> None:
        """Store (or, with ``None``/empty, clear) the API key for a provider."""
        with self._lock:
            if api_key:
                self._conn.execute(
                    "INSERT INTO agent_provider_keys (provider, api_key, updated_at)"
                    " VALUES (?, ?, ?) ON CONFLICT(provider) DO UPDATE SET"
                    " api_key = excluded.api_key, updated_at = excluded.updated_at",
                    (provider, api_key, _now()),
                )
            else:
                self._conn.execute(
                    "DELETE FROM agent_provider_keys WHERE provider = ?", (provider,)
                )
            self._conn.commit()

    def get_provider_key(self, provider: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT api_key FROM agent_provider_keys WHERE provider = ?", (provider,)
            ).fetchone()
        return str(row["api_key"]) if row is not None else None

    # -- messages ---------------------------------------------------------
    def append_message(self, session_id: str, role: str, content: str) -> str:
        now = _now()
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO agent_messages (session_id, role, content, created_at)"
                " VALUES (?, ?, ?, ?)",
                (session_id, str(role), str(content), now),
            )
            self._conn.execute(
                "UPDATE agent_sessions SET updated_at = ? WHERE id = ?", (now, session_id)
            )
            self._conn.commit()
            return str(cursor.lastrowid)

    def list_messages(self, session_id: str, *, limit: int | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT id, role, content, created_at FROM agent_messages"
            " WHERE session_id = ? ORDER BY id"
        )
        params: tuple[Any, ...] = (session_id,)
        if limit is not None:
            # Newest N, returned in ascending order so the transcript reads
            # forwards and the tail is what survives a context budget.
            sql = (
                "SELECT * FROM ("
                "  SELECT id, role, content, created_at FROM agent_messages"
                "  WHERE session_id = ? ORDER BY id DESC LIMIT ?"
                ") ORDER BY id"
            )
            params = (session_id, int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # -- tool calls -------------------------------------------------------
    def start_tool_call(
        self, session_id: str, tool: str, args: dict[str, Any] | None = None
    ) -> str:
        call_id = uuid.uuid4().hex
        with self._lock:
            self._conn.execute(
                "INSERT INTO agent_tool_calls"
                " (id, session_id, tool_name, args_json, status, started_at)"
                " VALUES (?, ?, ?, ?, 'running', ?)",
                (call_id, session_id, str(tool), _dumps(dict(args or {})), _now()),
            )
            self._conn.commit()
        return call_id

    def finish_tool_call(
        self,
        call_id: str,
        status: str,
        *,
        result: Any = None,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        """Close a tool call and return the stored row (including duration).

        The caller emits ``tool.finished`` from this row, so the duration on the
        wire is the duration the log holds rather than a second measurement.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT started_at FROM agent_tool_calls WHERE id = ?", (call_id,)
            ).fetchone()
            if row is None:
                return None
            finished = datetime.now(UTC)
            started = datetime.fromisoformat(row["started_at"])
            duration_ms = max(0, int((finished - started).total_seconds() * 1000))
            self._conn.execute(
                "UPDATE agent_tool_calls SET status = ?, result_json = ?, error = ?,"
                " duration_ms = ?, finished_at = ? WHERE id = ?",
                (
                    str(status),
                    None if result is None else _dumps(result),
                    error,
                    duration_ms,
                    finished.isoformat(),
                    call_id,
                ),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM agent_tool_calls WHERE id = ?", (call_id,)
            ).fetchone()
        return self._tool_call_row(updated) if updated is not None else None

    @staticmethod
    def _tool_call_row(row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["call_id"] = out.pop("id")
        out["tool_name"] = out.pop("tool_name")
        out["args"] = _loads(out.pop("args_json"))
        out["result"] = _loads(out.pop("result_json"))
        return out

    def list_tool_calls(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM agent_tool_calls WHERE session_id = ? ORDER BY started_at, rowid",
                (session_id,),
            ).fetchall()
        return [self._tool_call_row(row) for row in rows]

    # -- runs -------------------------------------------------------------
    def save_run(
        self,
        session_id: str,
        call_id: str | None,
        args: dict[str, Any] | None,
        result: Any,
    ) -> str:
        run_id = uuid.uuid4().hex
        with self._lock:
            self._conn.execute(
                "INSERT INTO agent_runs"
                " (id, session_id, call_id, args_json, result_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, session_id, call_id, _dumps(dict(args or {})), _dumps(result), _now()),
            )
            self._conn.commit()
        return run_id

    @staticmethod
    def _run_row(row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["run_id"] = out.pop("id")
        out["args"] = _loads(out.pop("args_json"))
        out["result"] = _loads(out.pop("result_json"))
        return out

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
        return self._run_row(row) if row is not None else None

    def list_runs(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM agent_runs WHERE session_id = ? ORDER BY created_at, rowid",
                (session_id,),
            ).fetchall()
        return [self._run_row(row) for row in rows]

    # -- reports ----------------------------------------------------------
    def save_report(
        self,
        session_id: str,
        title: str,
        run_ids: list[str],
        markdown: str,
    ) -> str:
        """Store a rendered report. The markdown is the record, not a cache."""
        report_id = uuid.uuid4().hex
        with self._lock:
            self._conn.execute(
                "INSERT INTO agent_reports"
                " (id, session_id, title, run_ids_json, markdown, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    report_id,
                    session_id,
                    str(title or ""),
                    _dumps([str(run_id) for run_id in run_ids]),
                    markdown,
                    _now(),
                ),
            )
            self._conn.commit()
        return report_id

    @staticmethod
    def _report_row(row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["report_id"] = out.pop("id")
        out["run_ids"] = _loads(out.pop("run_ids_json")) or []
        return out

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM agent_reports WHERE id = ?", (report_id,)
            ).fetchone()
        return self._report_row(row) if row is not None else None

    def list_reports(self, session_id: str | None = None) -> list[dict[str, Any]]:
        """Reports newest-first; every session's when ``session_id`` is None."""
        with self._lock:
            if session_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM agent_reports ORDER BY created_at DESC, rowid DESC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM agent_reports WHERE session_id = ?"
                    " ORDER BY created_at DESC, rowid DESC",
                    (session_id,),
                ).fetchall()
        return [self._report_row(row) for row in rows]

    # -- events -----------------------------------------------------------
    def append_event(self, session_id: str, event: Event) -> Event:
        """Persist an event and return it with the stored (monotonic) id."""
        kind = str(event.kind)
        data = _dumps(event.payload())
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO agent_events (session_id, kind, data_json, created_at)"
                " VALUES (?, ?, ?, ?)",
                (session_id, kind, data, _now()),
            )
            self._conn.commit()
            event_id = int(cursor.lastrowid or 0)
        stored = event_from_stored(id=event_id, kind=kind, data=event.payload())
        # A kind this build does not know can still be written (the producer
        # is code in this build, so this is defensive); replay skips it.
        return stored if stored is not None else event

    def events_after(self, session_id: str, after_id: int | None = None) -> list[Event]:
        """Stored events strictly after ``after_id``, in id order."""
        with self._lock:
            if after_id is None:
                rows = self._conn.execute(
                    "SELECT id, kind, data_json FROM agent_events WHERE session_id = ? ORDER BY id",
                    (session_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, kind, data_json FROM agent_events"
                    " WHERE session_id = ? AND id > ? ORDER BY id",
                    (session_id, int(after_id)),
                ).fetchall()
        events: list[Event] = []
        for row in rows:
            data = _loads(row["data_json"])
            if not isinstance(data, dict):
                continue
            event = event_from_stored(id=int(row["id"]), kind=str(row["kind"]), data=data)
            if event is not None:
                events.append(event)
        return events

    # -- durable entities ---------------------------------------------------
    def put_entity(
        self,
        kind: str,
        entity_id: str,
        payload: dict[str, Any],
        revision: int | None = None,
    ) -> int:
        """Create (``revision`` None) or compare-and-swap update one entity.

        Returns the new revision. Raises :class:`EntityConflict` carrying the
        stored revision when the caller's view is stale or the entity exists
        on create. The payload is opaque JSON: sessions, goals, settings and
        research records all travel through this one primitive.
        """
        now = _now()
        encoded = _dumps(payload)
        with self._lock:
            if revision is None:
                try:
                    self._conn.execute(
                        "INSERT INTO agent_entities"
                        " (kind, entity_id, payload_json, revision, created_at, updated_at)"
                        " VALUES (?, ?, ?, 1, ?, ?)",
                        (kind, entity_id, encoded, now, now),
                    )
                except sqlite3.IntegrityError:
                    self._conn.rollback()
                    row = self._conn.execute(
                        "SELECT revision FROM agent_entities WHERE kind = ? AND entity_id = ?",
                        (kind, entity_id),
                    ).fetchone()
                    raise EntityConflict(
                        kind, entity_id, int(row["revision"]) if row is not None else 0
                    ) from None
                self._conn.commit()
                return 1
            cursor = self._conn.execute(
                "UPDATE agent_entities SET payload_json = ?, revision = revision + 1,"
                " updated_at = ? WHERE kind = ? AND entity_id = ? AND revision = ?",
                (encoded, now, kind, entity_id, int(revision)),
            )
            if cursor.rowcount == 0:
                row = self._conn.execute(
                    "SELECT revision FROM agent_entities WHERE kind = ? AND entity_id = ?",
                    (kind, entity_id),
                ).fetchone()
                raise EntityConflict(
                    kind, entity_id, int(row["revision"]) if row is not None else 0
                )
            self._conn.commit()
            return int(revision) + 1

    def get_entity(self, kind: str, entity_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM agent_entities WHERE kind = ? AND entity_id = ?",
                (kind, entity_id),
            ).fetchone()
        return self._entity_row(row) if row is not None else None

    def list_entities(self, kind: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM agent_entities WHERE kind = ? ORDER BY entity_id", (kind,)
            ).fetchall()
        return [self._entity_row(row) for row in rows]

    def delete_entity(self, kind: str, entity_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM agent_entities WHERE kind = ? AND entity_id = ?",
                (kind, entity_id),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    @staticmethod
    def _entity_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "kind": row["kind"],
            "entity_id": row["entity_id"],
            "data": _loads(row["payload_json"]),
            "revision": int(row["revision"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> AgentStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

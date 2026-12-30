"""Durable desk state in its own sqlite file (reuses WorkspaceStore's row store)."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from tradex_application.desk.state_codec import (
    DeskBlobError,
    state_from_blob,
    state_to_blob,
)
from tradex_application.desk.workspace import DeskState
from tradex_domain.paths import default_runtime_dir

from tradex_interfaces.workspace_store import WorkspaceStore

LAYOUT_ID = "intraday-edge:desk"


def default_desk_db_path() -> str:
    return os.environ.get("TRADEX_DESK_DB") or str(default_runtime_dir() / "desk.sqlite")


class DeskStateStore:
    def __init__(self, db_path: str | Path) -> None:
        self._store = WorkspaceStore(db_path)

    def load(self) -> tuple[DeskState, int]:
        row = self._store.get(LAYOUT_ID)
        if row is None:
            return DeskState(), 0
        data = row["data"]
        rev = data.get("intent_rev") if isinstance(data, dict) else None
        if not isinstance(rev, int) or isinstance(rev, bool):
            raise DeskBlobError("desk blob has no integer intent_rev")
        return state_from_blob(data), rev

    def save(self, state: DeskState, intent_rev: int) -> None:
        # Sole writer: the client-facing revision is intent_rev, not the row revision.
        blob = {**state_to_blob(state), "intent_rev": intent_rev}
        self._store.put(LAYOUT_ID, blob, None, True)

    def close(self) -> None:
        self._store.close()


class SelectionLog:
    """Every status change of a desk candidate, in the desk's own sqlite file.

    One row per change: ``was``/``now`` are candidate statuses, ``None`` on the
    side where the stock was not on the desk. Times are naive IST.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS selection_log "
            "(at TEXT NOT NULL, symbol TEXT NOT NULL, was TEXT, now TEXT)"
        )
        self._db.commit()
        # Rows are appended in time order, so the last row per symbol is its status.
        self._last: dict[str, str] = {
            symbol: now
            for symbol, now in self._db.execute(
                "SELECT symbol, now FROM selection_log ORDER BY rowid"
            )
        }
        self._last = {symbol: now for symbol, now in self._last.items() if now is not None}

    def record(self, statuses: Mapping[str, str], at: datetime) -> None:
        """Log what differs from the last call; an unchanged desk writes nothing."""
        changes = [
            (symbol, self._last.get(symbol), statuses.get(symbol))
            for symbol in sorted({*self._last, *statuses})
            if self._last.get(symbol) != statuses.get(symbol)
        ]
        if not changes:
            return
        stamp = at.isoformat(timespec="seconds")
        with self._db:
            self._db.executemany(
                "INSERT INTO selection_log VALUES (?, ?, ?, ?)",
                [(stamp, symbol, was, now) for symbol, was, now in changes],
            )
        self._last = dict(statuses)

    def day(self, day: str) -> list[dict[str, str | None]]:
        rows = self._db.execute(
            "SELECT at, symbol, was, now FROM selection_log WHERE at LIKE ? ORDER BY rowid",
            (f"{day}%",),
        )
        return [dict(zip(("at", "symbol", "was", "now"), row, strict=True)) for row in rows]

    def close(self) -> None:
        self._db.close()


class StoreBinding:
    """DeskBinding over a DeskStateStore (``store=None``: in memory, for tests)."""

    def __init__(
        self,
        limits: Any,
        state: DeskState | None = None,
        rev: int = 0,
        store: DeskStateStore | None = None,
    ) -> None:
        self.limits = limits
        self.lock = asyncio.Lock()
        self._store = store
        self._state = state if state is not None else DeskState()
        self._rev = rev
        #: Set by the app when the desk is durable; routes log through it.
        self.selection_log: SelectionLog | None = None

    def get(self) -> tuple[DeskState, int]:
        return self._state, self._rev

    def set(self, state: DeskState, *, bump: bool) -> int:
        rev = self._rev + 1 if bump else self._rev
        if self._store is not None:
            self._store.save(state, rev)  # persist first: a failed write leaves memory unchanged
        self._state, self._rev = state, rev
        return rev

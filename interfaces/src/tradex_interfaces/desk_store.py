"""Durable desk state in its own sqlite file (reuses WorkspaceStore's row store)."""

from __future__ import annotations

import asyncio
import os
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

    def get(self) -> tuple[DeskState, int]:
        return self._state, self._rev

    def set(self, state: DeskState, *, bump: bool) -> int:
        rev = self._rev + 1 if bump else self._rev
        if self._store is not None:
            self._store.save(state, rev)  # persist first: a failed write leaves memory unchanged
        self._state, self._rev = state, rev
        return rev

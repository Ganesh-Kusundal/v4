"""Open the brain store for reading without creating or modifying it."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tradex_execution.validation_report_store import ValidationReportStore


def open_read_only(cls: Any, path: Path, **attrs: Any) -> Any:
    """*cls* (the ledger or the report store) over a read-only connection to *path*.

    Their constructors run DDL, an ALTER and ``journal_mode=WAL`` on the user's file,
    which a read must not do; their read methods only need ``_conn``.
    """
    obj = cls.__new__(cls)  # shortcut: skips __init__ on purpose; revisit if it grows state
    # A WAL file is open somewhere (a worker) when -wal exists: read through it. Without
    # one nobody has the file open, and a plain read-only open would still create empty
    # -wal/-shm files, so open it immutable instead.
    # shortcut: a writer opening in the gap is not seen; fine for a read.
    flags = "mode=ro" if Path(f"{path}-wal").exists() else "mode=ro&immutable=1"
    obj._conn = sqlite3.connect(f"{path.resolve().as_uri()}?{flags}", uri=True,
                                check_same_thread=False)
    obj._conn.row_factory = sqlite3.Row
    for key, value in attrs.items():
        setattr(obj, key, value)
    return obj


def open_reports_read_only(
    path: Path, rehydrate: Callable[[dict[str, Any]], Any],
) -> ValidationReportStore | None:
    """The report store at *path*, or ``None`` when there is no file or no reports in it.

    ``None`` means nothing was evaluated: the ledger can exist before any report.
    """
    if not path.exists():
        return None
    store = open_read_only(ValidationReportStore, path, _rehydrate=rehydrate, _path=str(path))
    try:
        has_table = store._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'tradex_validation_report'"
        ).fetchone()
    except BaseException:
        store.close()
        raise
    if has_table:
        return store
    store.close()
    return None

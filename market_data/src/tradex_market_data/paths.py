"""Datalake path anchoring — serve must find data/ regardless of process cwd.

Why this module exists: every consumer used to hand ParquetStorage the bare
relative literal ``"data/"``, which silently resolves against the *process*
cwd. When ``tradex serve`` is launched from anywhere but the repo root (on
2026-09-02: from ``trading/``), the root pointed at a nonexistent directory
and the chart API served ``source: "none"`` with zero bars — the frontend
rendered an empty shell and replay never opened.

The anchor resolves the repo root from ``tradex_domain.paths.REPO_ROOT``,
the single source of truth for repo-root anchoring.

W1B T2: :func:`datalake_root` is the only resolver and is evaluated at call
time — ``$TRADEX_DATALAKE_ROOT`` set after import now takes effect. The old
import-time ``DATALAKE_ROOT`` constant survives only as a module-level
``__getattr__`` shim (PEP 562) so stale importers outside W1B ownership keep
working; each such import resolves fresh at import time. INT deletes the
shim when the last stale importer switches (latest 4c) — see W1B report.

W1B T1: :func:`lake_lock` is the single-writer lock — cross-process
(``flock`` on ``<root>/.lake.lock``) and re-entrant within one thread, so
a caller holding it can nest ``ParquetStorage.upsert`` holding it again
without deadlocking against itself.
"""

from __future__ import annotations

import fcntl
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from tradex_domain.paths import REPO_ROOT

#: Env override (``TRADEX_*``, matching the rest of the config surface). The
#: anchored default assumes the real lake sits at ``<repo>/data``; a fixture, a
#: shared mount or a CI job needs to point somewhere else without editing a
#: constant. Read at call time by :func:`datalake_root`.
_ENV_VAR = "TRADEX_DATALAKE_ROOT"


def datalake_root() -> Path:
    """Return the datalake root as a Path, resolved at call time.

    ``$TRADEX_DATALAKE_ROOT`` when set (non-empty), else ``<repo>/data``.
    Absolute either way, so a chdir mid-process can never move the store out
    from under a running server.
    """
    override = os.environ.get(_ENV_VAR, "").strip()
    return Path(override) if override else REPO_ROOT / "data"


def store_lake_root(store: object) -> Path | None:
    """The lake root whose lock a store's writes take (I1/I2).

    ``ParquetStorage.upsert`` locks ``_ohlcv_root.parent`` — that is the
    root a multi-write caller (reconcile) must lock too, even when the store was
    built with an ohlcv-suffixed ``base_path`` (locking ``base_path`` would
    create a second, divergent lock file). Falls back to ``base_path``
    (dropping a trailing ``ohlcv`` segment). A duck-typed in-memory store
    has no identifiable root and returns ``None`` — callers treat that as
    "no cross-process lock needed", never as the real ``datalake_root()``
    (which would create a lock file in the production lake).
    """
    ohlcv_root = getattr(store, "_ohlcv_root", None)
    if ohlcv_root is not None:
        return Path(ohlcv_root).parent
    base_path = getattr(store, "base_path", None)
    if base_path is None:
        return None
    base = Path(base_path)
    return base.parent if base.name == "ohlcv" else base


def __getattr__(name: str) -> str:
    """Shim for the retired import-time ``DATALAKE_ROOT`` constant.

    ``from tradex_market_data.paths import DATALAKE_ROOT`` in stale importers
    (outside W1B ownership — listed in the W1B report for INT) resolves here,
    fresh at that import. Owned importers use :func:`datalake_root` directly.
    """
    if name == "DATALAKE_ROOT":
        return str(datalake_root())
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# --------------------------------------------------------------------- lake lock

#: Per-root re-entrant lock state: (thread lock, flock fd, hold depth).
_locks: dict[str, tuple[threading.RLock, threading.Lock, list]] = {}
_locks_guard = threading.Lock()


def _lock_state(key: str) -> tuple[threading.RLock, threading.Lock, list]:
    with _locks_guard:
        state = _locks.get(key)
        if state is None:
            state = (threading.RLock(), threading.Lock(), [0, None])
            _locks[key] = state
        return state


@contextmanager
def lake_lock(root: Path | str) -> Iterator[None]:
    """Hold the single-writer lock for the lake at *root*.

    Cross-process: an exclusive ``flock`` on ``<root>/.lake.lock``, acquired
    blocking — a second writer waits rather than racing a partition.
    Re-entrant: the same thread may nest (depth-counted); the flock is taken
    once at depth 0 and released at depth 0. Other threads serialize on the
    per-root RLock.
    """
    path = Path(root)
    path.mkdir(parents=True, exist_ok=True)
    rlock, _guard, depth = _lock_state(str(path.resolve()))
    rlock.acquire()
    try:
        if depth[0] == 0:
            handle = open(path / ".lake.lock", "w")  # noqa: SIM115 — held for the block
            fcntl.flock(handle, fcntl.LOCK_EX)
            depth[1] = handle
        depth[0] += 1
        try:
            yield
        finally:
            depth[0] -= 1
            if depth[0] == 0 and depth[1] is not None:
                handle = depth[1]
                depth[1] = None
                try:
                    fcntl.flock(handle, fcntl.LOCK_UN)
                finally:
                    handle.close()
    finally:
        rlock.release()


#: Market Overview benchmarks stored in the lake beside the equity universe:
#: lake symbol -> the Dhan master instrument (exchange, symbol) it comes from.
#: Lake symbols carry no spaces (they are partition names). Stock analytics
#: (breadth, screeners, momentum) must leave these out: an index is not a stock.
BENCHMARK_SYMBOLS: dict[str, tuple[str, str]] = {
    "NIFTY": ("IDX", "NIFTY"),
    "BANKNIFTY": ("IDX", "BANKNIFTY"),
    "SENSEX": ("IDX", "SENSEX"),
    "INDIAVIX": ("IDX", "INDIA VIX"),
    "NIFTYIT": ("IDX", "NIFTYIT"),
    "NIFTYAUTO": ("IDX", "NIFTY AUTO"),
    "NIFTYPHARMA": ("IDX", "NIFTY PHARMA"),
    "NIFTYFMCG": ("IDX", "NIFTY FMCG"),
    "NIFTYMETAL": ("IDX", "NIFTY METAL"),
    "NIFTYENERGY": ("IDX", "NIFTY ENERGY"),
    "NIFTYREALTY": ("IDX", "NIFTY REALTY"),
    "FINNIFTY": ("IDX", "FINNIFTY"),
    "NIFTYPSUBANK": ("IDX", "NIFTY PSU BANK"),
    "NIFTYHEALTHCARE": ("IDX", "NIFTY HEALTHCARE"),
    "NIFTYOILANDGAS": ("IDX", "NIFTY OIL AND GAS"),
    "NIFTYCONSRDURBL": ("IDX", "NIFTY CONSR DURBL"),
    "NIFTYMEDIA": ("IDX", "NIFTY MEDIA"),
    "NIFTYINFRA": ("IDX", "NIFTYINFRA"),
    "NIFTYINDDEFENCE": ("IDX", "NIFTY IND DEFENCE"),
    "GOLDBEES": ("NSE", "GOLDBEES"),
}

__all__ = ["BENCHMARK_SYMBOLS", "datalake_root", "lake_lock", "store_lake_root"]

"""Out-of-process DuckDB/PyArrow compute port for lake queries and screeners."""

from __future__ import annotations

import multiprocessing
import os
import sys
import threading
from types import SimpleNamespace
from typing import Any, Protocol


class LakeComputePort(Protocol):
    """Port for executing registered lake compute operations."""

    def call(
        self,
        op: str,
        payload: dict[str, Any],
        *,
        timeout_s: float = 65.0,
    ) -> dict[str, Any]: ...

    def close(self) -> None: ...


def _dispatch(op: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Execute one registered lake op using module attributes resolved at call time."""
    if op == "ping":
        return {"ok": True, "pid": os.getpid()}

    from tradex_interfaces.lake import intraday, queries, screeners

    if op == "breadth":
        return screeners.run_breadth(int(payload["dma"]), int(payload["days"]))
    if op == "momentum":
        return screeners.run_momentum(
            int(payload["lookback"]),
            str(payload["direction"]),
            int(payload["limit"]),
            float(payload["min_price"]),
            bool(payload["only_above_sma50"]),
        )
    if op == "intraday_screener":
        raw_symbols = payload.get("symbols")
        symbols = list(raw_symbols) if raw_symbols is not None else None
        return intraday.run_intraday_screener(
            int(payload["limit"]),
            float(payload["min_price"]),
            int(payload["min_avg_volume"]),
            symbols=symbols,
            order_by=str(payload.get("order_by", "rank")),
        )
    if op == "query":
        raw_months = payload.get("months") or ()
        months = tuple((int(y), int(m)) for y, m in raw_months)
        return queries.run_query(
            str(payload["sql"]),
            int(payload["limit"]),
            symbols=tuple(payload.get("symbols") or ()),
            months=months,
        )
    if op == "bars":
        body = SimpleNamespace(
            timeframe=str(payload.get("timeframe", "1d")),
            start=str(payload["start"]),
            end=str(payload["end"]),
            symbols=list(payload["symbols"]),
            limit=int(payload.get("limit", 5000)),
        )
        return queries.run_bars(body)
    if op == "schema":
        return queries.run_schema(str(payload.get("view", "ohlcv")))
    if op == "symbols":
        return queries.run_symbols()
    if op == "date_range":
        return queries.run_date_range(str(payload["symbol"]))
    return {"ok": False, "error": "query_failed", "detail": f"unknown lake op: {op!r}"}


def _worker_main(conn: Any, sys_path: list[str] | tuple[str, ...]) -> None:
    """Top-level spawn-safe loop running registered lake ops outside the gateway GIL."""
    seen: set[str] = set()
    merged: list[str] = []
    for entry in (*sys_path, *sys.path):
        if entry not in seen:
            seen.add(entry)
            merged.append(entry)
    sys.path[:] = merged

    try:
        while True:
            try:
                msg = conn.recv()
            except (EOFError, OSError):
                break
            if msg is None:
                break
            op, payload, data_root = msg
            prev_root = os.environ.get("TRADEX_DATALAKE_ROOT")
            try:
                if data_root is not None:
                    os.environ["TRADEX_DATALAKE_ROOT"] = data_root
                result = _dispatch(op, payload)
            except Exception as exc:  # noqa: BLE001 - isolate worker failures across IPC
                result = {"ok": False, "error": "query_failed", "detail": str(exc)}
            finally:
                if data_root is not None:
                    if prev_root is None:
                        os.environ.pop("TRADEX_DATALAKE_ROOT", None)
                    else:
                        os.environ["TRADEX_DATALAKE_ROOT"] = prev_root
            try:
                conn.send(result)
            except (BrokenPipeError, EOFError, OSError):
                break
    finally:
        try:
            conn.close()
        except OSError:
            pass


class InProcessLakeAdapter:
    """Default in-process adapter for unit tests and ``create_app()``."""

    def call(
        self,
        op: str,
        payload: dict[str, Any],
        *,
        timeout_s: float = 65.0,
    ) -> dict[str, Any]:
        del timeout_s
        return _dispatch(op, payload)

    def close(self) -> None:
        return None


class SubprocessLakeAdapter:
    """Runs registered lake ops in a single spawned child process outside the gateway GIL."""

    def __init__(self) -> None:
        self._ctx = multiprocessing.get_context("spawn")
        self._call_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._proc: Any = None
        self._conn: Any = None
        self._closed = False

    @staticmethod
    def _terminate_process(proc: Any, conn: Any) -> None:
        # Terminate before closing conn so an in-flight conn.poll() wakes immediately on EOF.
        if proc is not None:
            try:
                if proc.is_alive():
                    proc.terminate()
                    proc.join(timeout=0.5)
                if proc.is_alive():
                    proc.kill()
                    proc.join(timeout=0.5)
            except Exception:  # noqa: BLE001 - teardown must never raise
                pass
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def _is_closed(self) -> bool:
        with self._state_lock:
            return self._closed

    def _terminate_if_current(self, proc: Any, conn: Any) -> None:
        clear = False
        with self._state_lock:
            if self._proc is proc and self._conn is conn:
                self._proc = None
                self._conn = None
                clear = True
        if clear:
            self._terminate_process(proc, conn)

    def _ensure_worker(self) -> tuple[Any, Any] | None:
        with self._state_lock:
            if self._closed:
                return None
            if self._proc is not None and self._proc.is_alive() and self._conn is not None:
                return self._proc, self._conn
            old_proc, old_conn = self._proc, self._conn
            self._proc = None
            self._conn = None
        self._terminate_process(old_proc, old_conn)

        parent_conn, child_conn = self._ctx.Pipe(duplex=True)
        proc = self._ctx.Process(
            target=_worker_main,
            args=(child_conn, list(sys.path)),
            name="tradex-lake-worker",
            daemon=True,
        )
        try:
            proc.start()
        except Exception:
            for c in (parent_conn, child_conn):
                try:
                    c.close()
                except OSError:
                    pass
            raise
        child_conn.close()

        with self._state_lock:
            if self._closed:
                reject = True
            else:
                self._proc = proc
                self._conn = parent_conn
                reject = False
        if reject:
            self._terminate_process(proc, parent_conn)
            return None
        return proc, parent_conn

    def call(
        self,
        op: str,
        payload: dict[str, Any],
        *,
        timeout_s: float = 65.0,
    ) -> dict[str, Any]:
        from tradex_interfaces.lake import store

        data_root = str(store.data_root())
        with self._call_lock:
            if self._is_closed():
                return {"ok": False, "error": "query_failed", "detail": "lake worker closed"}
            worker = self._ensure_worker()
            if worker is None:
                return {"ok": False, "error": "query_failed", "detail": "lake worker closed"}
            proc, conn = worker
            try:
                conn.send((op, payload, data_root))
            except (BrokenPipeError, EOFError, OSError, ValueError) as exc:
                self._terminate_if_current(proc, conn)
                if self._is_closed():
                    return {"ok": False, "error": "query_failed", "detail": "lake worker closed"}
                return {
                    "ok": False,
                    "error": "query_failed",
                    "detail": f"lake worker send failed for op {op!r}: {exc}",
                }
            try:
                ready = conn.poll(timeout_s)
            except (OSError, ValueError) as exc:
                self._terminate_if_current(proc, conn)
                if self._is_closed():
                    return {"ok": False, "error": "query_failed", "detail": "lake worker closed"}
                return {
                    "ok": False,
                    "error": "query_failed",
                    "detail": f"lake worker poll failed for op {op!r}: {exc}",
                }
            if not ready:
                self._terminate_if_current(proc, conn)
                if self._is_closed():
                    return {"ok": False, "error": "query_failed", "detail": "lake worker closed"}
                return {
                    "ok": False,
                    "error": "query_timeout",
                    "detail": f"lake worker op {op!r} timed out after {timeout_s}s",
                }
            try:
                result = conn.recv()
            except (EOFError, BrokenPipeError, OSError, ValueError) as exc:
                self._terminate_if_current(proc, conn)
                if self._is_closed():
                    return {"ok": False, "error": "query_failed", "detail": "lake worker closed"}
                return {
                    "ok": False,
                    "error": "query_failed",
                    "detail": f"lake worker exited during op {op!r}: {exc}",
                }
            if not isinstance(result, dict):
                return {
                    "ok": False,
                    "error": "query_failed",
                    "detail": f"lake worker returned invalid response for op {op!r}",
                }
            return result

    def close(self) -> None:
        with self._state_lock:
            self._closed = True
            proc, conn = self._proc, self._conn
            self._proc = None
            self._conn = None
        self._terminate_process(proc, conn)

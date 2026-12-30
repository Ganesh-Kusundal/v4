"""Lake gap-sync orchestration, locking, and background job state."""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

from tradex_runtime.live import build_broker_from_env

from tradex_interfaces.lake import store

# Module constant so tests can point the run away from the real credentials.
ENV_FILE: Path = Path(__file__).resolve().parents[4] / ".env.local"


def run_gap_sync(args: dict[str, Any]) -> dict[str, Any]:
    """Bridge ``cmd_gap_sync`` contract behind the core lake door.

    Clamps, broker probe order and report fields are the contract the UI
    reads; they came from the retired bridge script and must not drift.
    """
    from tradex_config.env import load_env_file

    if ENV_FILE.exists():
        load_env_file(ENV_FILE)
    raw_symbols = args.get("symbols")
    symbols_filter = (
        [str(s) for s in raw_symbols if str(s).strip()]
        if isinstance(raw_symbols, list) and raw_symbols
        else None
    )
    lookback_days = max(1, min(90, int(args.get("lookback_days", 45) or 45)))
    budget_seconds = max(10, min(3600, int(args.get("budget_seconds", 900) or 900)))
    dry_run = bool(args.get("dry_run", False))

    instruments = store.discover_existing_instruments(symbols_filter)
    if not instruments:
        return {
            "ok": False,
            "error": "no_matching_existing_symbols",
            "synced_symbols": 0,
        }

    from tradex_domain.market_calendar import NSE_HOLIDAYS
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_market_data.sync_service import (
        SyncConfig,
        SyncLocked,
        SyncService,
        sync_lock,
    )

    end = store.now()
    start = end - timedelta(days=lookback_days)
    parquet_store = ParquetStorage(store.data_root())

    if dry_run:
        from tradex_brokers import PaperBroker

        broker: Any = PaperBroker()
        svc = SyncService(
            broker,
            parquet_store,
            SyncConfig(
                timeframe="1m",
                batch_size=20,
                max_workers=4,
                budget_seconds=budget_seconds,
            ),
        )
        scan = svc.scan(instruments, start, end, holidays=NSE_HOLIDAYS)
        return {
            "ok": True,
            "dry_run": True,
            "existing_symbols_checked": len(instruments),
            "gapped_symbols_count": len(scan.gaps),
            "gapped_symbols_sample": [inst.symbol for inst, _ in scan.gaps[:20]],
            "window_start": start.date().isoformat(),
            "window_end": end.date().isoformat(),
        }

    from tradex_market_data.symbol_resolve import resolve_universe_symbols
    broker = None
    broker_name = ""
    errors: list[str] = []
    for candidate in ("dhan", "upstox"):
        try:
            b = build_broker_from_env(candidate)
            b.connect()
            broker = b
            broker_name = candidate
            break
        except Exception as exc:
            errors.append(f"{candidate}: {exc}")

    if broker is None:
        return {
            "ok": False,
            "error": "broker_unavailable",
            "detail": "; ".join(errors),
            "synced_symbols": 0,
        }

    resolved = resolve_universe_symbols(broker, instruments)
    active_instruments = resolved.ok or instruments
    quarantined_count = len(resolved.quarantine)
    renamed_count = len(resolved.renamed)

    svc = SyncService(
        broker,
        parquet_store,
        SyncConfig(
            timeframe="1m",
            batch_size=20,
            max_workers=4,
            budget_seconds=budget_seconds,
        ),
    )

    try:
        with sync_lock(store.data_root()):
            report = svc.converge(
                active_instruments, start, end, holidays=NSE_HOLIDAYS
            )
    except SyncLocked as exc:
        return {
            "ok": False,
            "error": "sync_locked",
            "detail": str(exc),
        }

    if getattr(report, "written", 0) > 0:
        store.invalidate_lake_cache()

    return {
        "ok": True,
        "dry_run": False,
        "broker": broker_name,
        "existing_symbols_checked": len(instruments),
        "resolved_symbols": len(active_instruments),
        "renamed_count": renamed_count,
        "quarantined_count": quarantined_count,
        "requested": report.requested,
        "fetched": report.fetched,
        "written": report.written,
        "converged": report.converged,
        "skipped_count": len(report.skipped),
        "failed_count": len(report.failed),
        "elapsed_s": round(report.elapsed_s, 2),
    }


_gap_sync_lock = threading.Lock()
_gap_sync_job: dict[str, Any] = {
    "status": "idle",
    "started_at": None,
    "finished_at": None,
    "last_report": None,
    "last_error": None,
}


def gap_sync_status() -> dict[str, Any]:
    with _gap_sync_lock:
        return dict(_gap_sync_job)


def reset_gap_sync_job_for_tests() -> None:
    with _gap_sync_lock:
        _gap_sync_job.update(
            status="idle", started_at=None, finished_at=None, last_report=None, last_error=None
        )


def record_report(report: dict[str, Any]) -> None:
    with _gap_sync_lock:
        _gap_sync_job["last_report"] = report
        if report.get("ok") is True:
            _gap_sync_job["status"] = "completed"
            _gap_sync_job["last_error"] = None
        else:
            _gap_sync_job["status"] = "failed"
            _gap_sync_job["last_error"] = str(
                report.get("detail") or report.get("error") or "gap_sync_failed"
            )


def _gap_sync_worker(args: dict[str, Any]) -> None:
    try:
        report = run_gap_sync(args)
    except Exception as exc:  # converge failures settle as a failed job
        report = {"ok": False, "error": "gap_sync_failed", "detail": str(exc)}
    with _gap_sync_lock:
        _gap_sync_job["finished_at"] = store.now().isoformat()
        _gap_sync_job["last_report"] = report
        if report.get("ok") is True:
            _gap_sync_job["status"] = "completed"
            _gap_sync_job["last_error"] = None
        else:
            _gap_sync_job["status"] = "failed"
            _gap_sync_job["last_error"] = str(
                report.get("detail") or report.get("error") or "gap_sync_failed"
            )


def start_background(args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    with _gap_sync_lock:
        if _gap_sync_job["status"] == "running":
            return False, dict(_gap_sync_job)
        _gap_sync_job.update(
            status="running",
            started_at=store.now().isoformat(),
            finished_at=None,
            last_error=None,
        )
        status = dict(_gap_sync_job)
    threading.Thread(target=_gap_sync_worker, args=(args,), daemon=True).start()
    return True, status

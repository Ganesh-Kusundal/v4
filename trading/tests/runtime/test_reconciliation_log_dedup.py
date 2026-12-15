"""Repeated identical adoption verdicts log once; a change logs again."""

from __future__ import annotations

import logging

from tradex_runtime.reconciliation_monitor import ReconciliationMonitor


class _Plan:
    def __init__(self, *, adopted: int = 0, cleared: int = 0) -> None:
        self.positions = {f"NSE:A{i}": object() for i in range(adopted)}
        self.cleared = {f"NSE:C{i}": object() for i in range(cleared)}
        self.skipped: dict[str, str] = {}
        self.retained: dict[str, object] = {}

    @property
    def is_empty(self) -> bool:
        return not (self.positions or self.cleared or self.skipped)

    def as_log_rows(self) -> list[dict[str, object]]:
        return [
            {"instrument_id": iid, "action": "adopted"}
            for iid in sorted(self.positions)
        ]


class _Read:
    positions = (object(),)

    def as_log_dict(self) -> dict[str, object]:
        return {"ok": True, "failed": False, "partial": False}


class _Outcome:
    def __init__(self, *, applied: bool = True, adopted: int = 0,
                 refusal: str = "", read: _Read | None = None) -> None:
        self.applied = applied
        self.adoption = _Plan(adopted=adopted)
        self.refusal = refusal
        self.read = read if read is not None else _Read()


def _log_records(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records]


def test_no_change_info_logs_once_until_outcome_changes(caplog) -> None:
    outcomes = iter([
        _Outcome(),
        _Outcome(),
        _Outcome(adopted=1),
        _Outcome(adopted=1),
        _Outcome(adopted=2),
    ])
    monitor = ReconciliationMonitor(reconcile=lambda: (), adopt=lambda: next(outcomes))
    with caplog.at_level(logging.INFO, logger="tradex_runtime.reconciliation_monitor"):
        monitor.poll_once()
        monitor.poll_once()
        assert len(caplog.records) == 1
        assert "no changes" in caplog.records[0].getMessage()

        monitor.poll_once()
        after_change = len(caplog.records)
        assert after_change > 1
        assert any("adoption complete" in m for m in _log_records(caplog))

        monitor.poll_once()
        assert len(caplog.records) == after_change

        monitor.poll_once()
        assert len(caplog.records) > after_change


def test_repeated_refusal_logs_once_and_change_logs_again(caplog) -> None:
    outcomes = iter([
        _Outcome(applied=False, refusal="venue_read_partial"),
        _Outcome(applied=False, refusal="venue_read_partial"),
        _Outcome(applied=False, refusal="venue_read_failed"),
    ])
    monitor = ReconciliationMonitor(reconcile=lambda: (), adopt=lambda: next(outcomes))
    with caplog.at_level(logging.WARNING, logger="tradex_runtime.reconciliation_monitor"):
        monitor.poll_once()
        monitor.poll_once()
        assert len(caplog.records) == 1
        assert "venue_read_partial" in caplog.records[0].getMessage()

        monitor.poll_once()
        assert len(caplog.records) == 2
        assert "venue_read_failed" in caplog.records[1].getMessage()


def test_change_in_venue_position_count_logs_again(caplog) -> None:
    read_two = _Read()
    read_two.positions = (object(), object())
    outcomes = iter([_Outcome(), _Outcome(), _Outcome(read=read_two)])
    monitor = ReconciliationMonitor(reconcile=lambda: (), adopt=lambda: next(outcomes))
    with caplog.at_level(logging.INFO, logger="tradex_runtime.reconciliation_monitor"):
        monitor.poll_once()
        monitor.poll_once()
        monitor.poll_once()
    messages = _log_records(caplog)
    assert len(messages) == 2
    assert "venue=1" in messages[0]
    assert "venue=2" in messages[1]

"""``tradex-brain validate`` over a scratch lake (``TRADEX_DATALAKE_ROOT``).

Five 1-minute sessions of a sine price for one symbol: enough for one
walk-forward fold (3 training days, 2 test days) at 5-minute bars, and far
too little to clear the bar, so the verdict is a fail.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta

import pandas as pd
import pytest
import tradex_agent.brain_cli as brain_cli
from tradex_agent.brain_cli import _parser, default_brain_db, main
from tradex_domain.paths import default_runtime_dir
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_replay.validation import rehydrate_report

_DAYS = [date(2026, 9, 21) + timedelta(days=d) for d in range(5)]  # Mon..Fri


@pytest.fixture(autouse=True)
def lake(tmp_path, monkeypatch):
    from tradex_market_data.lake_writer import LakeWriter
    from tradex_market_data.parquet_storage import ParquetStorage

    root = tmp_path / "lake"
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(root))
    rows = []
    for day_no, day in enumerate(_DAYS):
        for minute in range(375):
            px = round(1000 + 20 * math.sin((day_no * 375 + minute) / 40.0), 2)
            rows.append({
                "symbol": "ZZWAVE", "exchange": "NSE", "kind": "equity", "timeframe": "1m",
                "timestamp": datetime.combine(day, datetime.min.time())
                + timedelta(hours=9, minutes=15 + minute),
                "open": px, "high": px + 0.5, "low": px - 0.5, "close": px, "volume": 1000,
            })
    LakeWriter(root=str(root), store=ParquetStorage(str(root))).upsert(pd.DataFrame(rows))


def _validate(db) -> int:
    return main([
        "validate", "--strategy", "sma_cross", "--symbols", "ZZWAVE", "--timeframe", "5m",
        "--from", "2026-09-21", "--to", "2026-09-25", "--train-days", "3", "--test-days", "2",
        "--db", str(db),
    ])


def test_validate_prints_six_criteria_and_stores_the_report(tmp_path, capsys):
    db = tmp_path / "reports.sqlite"
    _validate(db)
    out = capsys.readouterr().out
    for name in (
        "oos_sharpe", "oos_round_trips", "oos_span_days", "net_pnl_at_2x_costs",
        "deflated_sharpe", "param_stability_share_of_grid",
    ):
        assert sum(line.split()[1:2] == [name] for line in out.splitlines()) == 1, out
    assert "passed:" in out
    store = ValidationReportStore(db, rehydrate=rehydrate_report)
    try:
        assert store.latest("sma_cross") is not None
    finally:
        store.close()


def test_validate_exit_code_is_one_when_the_bar_is_not_met(tmp_path, capsys):
    assert _validate(tmp_path / "reports.sqlite") == 1
    out = capsys.readouterr().out
    assert "passed: False" in out
    assert "FAIL" in out


def test_windows_default_to_trading_days_that_fit_the_lake():
    args = _parser().parse_args([
        "validate", "--strategy", "sma_cross", "--symbols", "A", "--timeframe", "5m",
        "--from", "2025-01-01", "--to", "2026-06-30",
    ])
    assert (args.train_days, args.test_days) == (250, 65)
    assert "trading days" in _parser()._subparsers._group_actions[0].choices[
        "validate"].format_help()


def test_the_default_store_is_a_brain_only_file(tmp_path, monkeypatch, capsys):
    assert default_brain_db() == default_runtime_dir() / "brain" / "brain.sqlite"
    db = tmp_path / "runtime" / "brain" / "brain.sqlite"  # parent does not exist yet
    monkeypatch.setattr(brain_cli, "default_brain_db", lambda: db)
    main([
        "validate", "--strategy", "sma_cross", "--symbols", "ZZWAVE", "--timeframe", "5m",
        "--from", "2026-09-21", "--to", "2026-09-25", "--train-days", "3", "--test-days", "2",
    ])
    assert f"in {db}" in capsys.readouterr().out
    store = ValidationReportStore(db, rehydrate=rehydrate_report)
    try:
        assert store.latest("sma_cross") is not None
    finally:
        store.close()


def test_validate_refuses_bracket_breakout(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main([
            "validate", "--strategy", "bracket_breakout", "--symbols", "ZZWAVE",
            "--timeframe", "5m", "--from", "2026-09-21", "--to", "2026-09-25",
        ])
    assert exit_info.value.code == 2
    assert "never fills" in capsys.readouterr().err

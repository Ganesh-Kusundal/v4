"""Tests for dynamic 501-stock Brain runner, CLI flags, menu, and live selector wiring."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from tradex_agent.brain_cli import _parser, main
from tradex_agent.brain_runs import load_bars, make_run_fn
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import SELECTOR_MENU, RuleSet
from tradex_domain.selector import SelectorSpec
from tradex_market_data.intraday_selector import select_intraday_watchlists
from tradex_replay.brain import BrainConfig, _menu


def _write_synthetic_lake(root, symbols: list[str], days: list[date]) -> None:
    from tradex_market_data.lake_writer import LakeWriter
    from tradex_market_data.parquet_storage import ParquetStorage

    rows = []
    for day_idx, day in enumerate(days):
        is_target = day == days[-1]
        for sym_idx, sym in enumerate(symbols):
            # Make first two symbols have high relative volume on the target day
            # and a clear breakout above prior close after 09:45.
            base_px = 100.0 + sym_idx * 10.0
            for m in range(180):  # 09:15 .. 12:14 (3 hours of 1m bars)
                ts = datetime.combine(day, time(9, 15)) + timedelta(minutes=m)
                if is_target and sym_idx < 2:
                    vol = 5000 if m <= 30 else 2000
                    # Above prev_sma at 09:45, dip below fast<slow around 09:50, then rally to cross up after 09:55
                    if m <= 30:
                        px = base_px + 5.0 - 0.1 * m
                    elif m <= 40:
                        px = base_px + 2.0 - 0.5 * (m - 30)
                    else:
                        px = base_px - 3.0 + 1.0 * (m - 40)
                else:
                    vol = 1000
                    px = base_px + 0.01 * (m % 10)
                rows.append(
                    {
                        "symbol": sym,
                        "exchange": "NSE",
                        "kind": "equity",
                        "timeframe": "1m",
                        "timestamp": ts,
                        "open": px,
                        "high": px + 0.5,
                        "low": px - 0.5,
                        "close": px + 0.1,
                        "volume": vol,
                    }
                )
    LakeWriter(root=str(root), store=ParquetStorage(str(root))).upsert(pd.DataFrame(rows))


def test_brain_run_with_selector_only_trades_watchlist_symbols_after_scan_time(
    tmp_path, monkeypatch
):
    lake_root = tmp_path / "lake"
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(lake_root))
    symbols = ["AAA", "BBB", "CCC", "DDD", "EEE"]
    start_day = date(2026, 9, 1)
    # 10 trading days (Mon-Fri)
    days = [
        start_day + timedelta(days=i)
        for i in range(14)
        if (start_day + timedelta(days=i)).weekday() < 5
    ][:10]
    _write_synthetic_lake(lake_root, symbols, days)

    spec = SelectorSpec(
        scan_time="09:45",
        rank_by="rel_vol",
        top_k=2,
        direction="long",
        min_price=Decimal("50"),
        vol_lookback_days=5,
        above_sma_days=5,
        rel_vol_min=Decimal("1.5"),
    )
    watchlists = select_intraday_watchlists(
        lake_root, spec, days[-1], days[-1], symbols=symbols
    )
    assert days[-1] in watchlists
    assert len(watchlists[days[-1]].picks) == 2

    warmup = load_bars(
        symbols,
        "5m",
        datetime.combine(days[0], time(9, 15)),
        datetime.combine(days[-2], time(15, 30)),
    )
    bars = load_bars(
        symbols,
        "5m",
        datetime.combine(days[-1], time(9, 15)),
        datetime.combine(days[-1], time(15, 30)),
    )
    rule_set = RuleSet(
        strategy_id="sma_cross",
        params={"fast": 3, "slow": 20},
        entry_window=("09:15", "15:00"),
        selector=spec,
    )
    run_fn = make_run_fn(lake_root=lake_root)
    result = run_fn(rule_set, bars, warmup=warmup)

    entry_fills = [f for f in result.fill_records if f.side.value == "BUY"]
    assert entry_fills, f"expected at least 1 entry fill, skipped={result.skipped}"
    for f in entry_fills:
        assert f.instrument.symbol in watchlists[f.timestamp.date()].picks
        assert f.timestamp.time() > time(9, 45)


def test_brain_run_memoizes_watchlists_by_selector_hash(tmp_path, monkeypatch):
    import tradex_agent.brain_runs as brain_runs

    calls = 0
    orig = brain_runs.select_intraday_watchlists

    def counting_select(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(brain_runs, "select_intraday_watchlists", counting_select)

    lake_root = tmp_path / "lake"
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(lake_root))
    symbols = ["AAA", "BBB", "CCC"]
    start_day = date(2026, 9, 1)
    days = [
        start_day + timedelta(days=i)
        for i in range(14)
        if (start_day + timedelta(days=i)).weekday() < 5
    ][:8]
    _write_synthetic_lake(lake_root, symbols, days)

    bars = load_bars(
        symbols,
        "5m",
        datetime.combine(days[-1], time(9, 15)),
        datetime.combine(days[-1], time(15, 30)),
    )
    spec = SelectorSpec(top_k=2, vol_lookback_days=3, above_sma_days=5, rel_vol_min=Decimal("1.0"))
    run_fn = make_run_fn(lake_root=lake_root)

    run_fn(RuleSet(strategy_id="sma_cross", params={"fast": 3, "slow": 20}, selector=spec), bars)
    run_fn(RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20}, selector=spec), bars)
    assert calls == 1


def test_brain_menu_offers_selector_menu_only_when_enabled():
    without = _menu("bracket_breakout")
    with_sel = _menu("bracket_breakout", has_selector=True)
    assert "selector.top_k" not in without
    for key in SELECTOR_MENU:
        assert key in with_sel


def test_brain_config_supports_universe():
    cfg = BrainConfig(
        symbols=("RELIANCE",),
        start=date(2025, 1, 1),
        end=date(2026, 6, 30),
        universe="nifty500",
    )
    assert cfg.universe == "nifty500"


def test_cli_universe_and_selector_validation(capsys):
    args = _parser().parse_args(
        [
            "run",
            "--strategy",
            "bracket_breakout",
            "--universe",
            "nifty500",
            "--selector",
            "--timeframe",
            "15m",
            "--from",
            "2024-01-01",
            "--to",
            "2026-12-18",
        ]
    )
    assert args.universe == "nifty500"
    assert args.selector is True
    assert args.symbols is None

    # Neither --symbols nor --universe
    rc = main(
        [
            "run",
            "--strategy",
            "bracket_breakout",
            "--from",
            "2024-01-01",
            "--to",
            "2026-12-18",
        ]
    )
    assert rc == 1
    assert "--symbols" in capsys.readouterr().out

    # --universe without --selector
    rc = main(
        [
            "run",
            "--strategy",
            "bracket_breakout",
            "--universe",
            "nifty500",
            "--from",
            "2024-01-01",
            "--to",
            "2026-12-18",
        ]
    )
    assert rc == 1
    assert "--selector" in capsys.readouterr().out


def test_rule_set_loader_wires_live_selector_watchlist(tmp_path, monkeypatch):
    from tradex_application.rule_set_files import RuleSetFile, save_rule_set_file
    from tradex_runtime.bar_rollup import BarRollup
    from tradex_runtime.rule_set_loader import load_rule_set_strategies

    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path / "no-lake"))

    spec = SelectorSpec(scan_time="09:45", top_k=2)
    file = RuleSetFile(
        name="nifty-selector-v1",
        rule_set=RuleSet(
            strategy_id="sma_cross",
            params={"fast": 3, "slow": 20},
            risk_fraction=Decimal("0.01"),
            selector=spec,
        ),
        symbols=(),
        timeframe="5m",
        universe="nifty500",
    )
    save_rule_set_file(file)

    tape = (Equity.of("NSE", "RELIANCE"), Equity.of("NSE", "TCS"), Equity.of("NSE", "INFY"))
    (strategy,) = load_rule_set_strategies(
        ["nifty-selector-v1"],
        feed_instruments=tape,
        session_risk_fraction=Decimal("0.01"),
        live=False,
    )
    assert isinstance(strategy, BarRollup)
    # Inner SquareOff -> RuleGate
    gate = strategy._inner._inner
    assert gate._scan_time == time(9, 45)
    assert gate._watchlist is not None

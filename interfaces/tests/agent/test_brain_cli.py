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
from tradex_analytics.validation_report import rehydrate_report
from tradex_domain.paths import default_runtime_dir
from tradex_execution.validation_report_store import ValidationReportStore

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


def test_validate_accepts_bracket_breakout():
    args = _parser().parse_args([
        "validate", "--strategy", "bracket_breakout", "--symbols", "ZZWAVE",
        "--timeframe", "5m", "--from", "2026-09-21", "--to", "2026-09-25",
    ])
    assert args.strategy == "bracket_breakout"
    assert not hasattr(brain_cli, "_NOT_VALIDATED")


def test_run_defaults_to_the_neighbour_proposer_and_refuses_an_unknown_one():
    args = _parser().parse_args([
        "run", "--strategy", "sma_cross", "--symbols", "A", "--from", "2024-01-01",
        "--to", "2026-12-17",
    ])
    assert (args.timeframe, args.proposer, args.db) == ("5m", "neighbour", None)
    assert args.no_square_off is False
    swing_args = _parser().parse_args([
        "run", "--strategy", "ema_cross_long", "--symbols", "A", "--timeframe", "1d",
        "--from", "2024-01-01", "--to", "2026-12-17", "--no-square-off",
    ])
    assert swing_args.no_square_off is True
    with pytest.raises(SystemExit):
        _parser().parse_args([
            "run", "--strategy", "sma_cross", "--symbols", "A", "--from", "2024-01-01",
            "--to", "2026-12-17", "--proposer", "oracle",
        ])


def test_run_prints_each_cycle_the_verdict_and_reads_each_day_once(tmp_path, monkeypatch, capsys):
    from decimal import Decimal

    from tradex_domain import OHLC, Candle, Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.value_objects import Price, Quantity
    from tradex_replay.backtest import BacktestResult

    start, end = date(2024, 1, 1), date(2025, 10, 1)  # 365 train + one 95-day slice + 180 holdout
    px = Price(value=Decimal(100))
    bars = [
        Candle(
            instrument=Equity.of("NSE", "AAA"), timeframe=Timeframe.M5,
            ohlc=OHLC(open=px, high=px, low=px, close=px), volume=Quantity(value=Decimal(1)),
            timestamp=datetime.combine(start + timedelta(days=d), datetime.min.time())
            + timedelta(hours=9, minutes=15 + 5 * i),
        )
        for d in range((end - start).days + 1)
        for i in range(4)
    ]
    requests = []

    def lake(symbols, timeframe, lo, hi):
        requests.append((lo.date(), hi.date()))
        return [b for b in bars if lo <= b.timestamp <= hi]

    def make_run_fn(**_):
        def run(rule_set, window, warmup=()):
            return BacktestResult(
                total_return=0.0, sharpe=rule_set.params["fast"] / 10, max_drawdown=0.0,
                num_trades=0, equity_curve=[1e6] * (len(window) + 1),
            )
        return run

    monkeypatch.setattr(brain_cli, "load_bars", lake)
    monkeypatch.setattr(brain_cli, "make_run_fn", make_run_fn)
    code = main([
        "run", "--strategy", "sma_cross", "--symbols", "AAA", "--from", str(start),
        "--to", str(end), "--db", str(tmp_path / "brain.sqlite"),
    ])
    out = capsys.readouterr().out
    assert code == 1
    assert sum(line.startswith("cycle 0 ") for line in out.splitlines()) == 1, out
    assert "proposals 2 tested, 0 adopted" in out
    assert sum(line.split()[:1] in (["PASS"], ["FAIL"]) for line in out.splitlines()) == 6
    assert "passed: False" in out
    assert "survivorship" in out.lower()
    assert "wall time:" in out
    spans = sorted(requests)
    assert all(a[1] < b[0] for a, b in zip(spans, spans[1:])), spans  # no day read twice


_RUN = ["run", "--strategy", "sma_cross", "--symbols", "AAA", "--from", "2024-01-01",
        "--to", "2026-12-17"]


@pytest.mark.parametrize("provider", [None, "", "echo"])
def test_proposer_model_needs_a_real_provider(provider, tmp_path, monkeypatch, capsys):
    if provider is None:
        monkeypatch.delenv("TRADEX_AGENT_PROVIDER", raising=False)
    else:
        monkeypatch.setenv("TRADEX_AGENT_PROVIDER", provider)
    code = main([*_RUN, "--proposer", "model", "--db", str(tmp_path / "b.sqlite")])
    assert code != 0
    assert "TRADEX_AGENT_PROVIDER" in capsys.readouterr().out


def _capture_proposer(monkeypatch):
    from tradex_replay.validation import ValidationRunError

    seen = {}

    def run_brain(*_, proposer, **__):
        seen["proposer"] = proposer
        raise ValidationRunError("stop here")

    monkeypatch.setattr(brain_cli, "run_brain", run_brain)
    return seen


def test_proposer_model_builds_the_configured_chat_model(tmp_path, monkeypatch):
    seen = _capture_proposer(monkeypatch)
    monkeypatch.setenv("TRADEX_AGENT_PROVIDER", "anthropic")
    built = []
    monkeypatch.setattr(brain_cli, "get_chat_model", lambda: built.append(1) or object())
    main([*_RUN, "--proposer", "model", "--db", str(tmp_path / "b.sqlite")])
    assert built == [1] and seen["proposer"].__name__ == "model_proposer"


def test_replay_uses_the_stored_replies_and_names_a_missing_run(tmp_path, monkeypatch, capsys):
    seen = _capture_proposer(monkeypatch)
    db = tmp_path / "b.sqlite"
    run_id = _model_run(db)
    main([*_RUN, "--replay", run_id, "--db", str(db)])
    assert seen["proposer"].__name__ == "replay_proposer"

    assert main([*_RUN, "--replay", "run99-nope", "--db", str(db)]) != 0
    assert "run99-nope" in capsys.readouterr().out


def _model_run(db, *, proposer="model", **config) -> str:
    """A stored run made with ``_RUN``'s arguments (plus *config* overrides)."""
    from dataclasses import asdict

    from tradex_domain.rule_set import RuleSet
    from tradex_execution.brain_ledger import BrainLedger
    from tradex_replay.brain import BrainConfig

    made = BrainConfig(symbols=("AAA",), start=date(2024, 1, 1), end=date(2026, 12, 17))
    ledger = BrainLedger(db)
    run_id = ledger.create_run(
        {**asdict(made), **config, "proposer": proposer},
        RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20}),
    )
    ledger.close()
    return run_id


def test_replay_refuses_arguments_that_differ_from_the_original_run(tmp_path, monkeypatch, capsys):
    seen = _capture_proposer(monkeypatch)
    db = tmp_path / "b.sqlite"
    run_id = _model_run(db, timeframe="15m")
    assert main([*_RUN, "--replay", run_id, "--db", str(db)]) == 1
    assert "timeframe is '5m' here but '15m' in that run" in capsys.readouterr().out
    assert seen == {}


def test_replay_refuses_a_run_the_model_did_not_propose_for(tmp_path, monkeypatch, capsys):
    seen = _capture_proposer(monkeypatch)
    db = tmp_path / "b.sqlite"
    run_id = _model_run(db, proposer="neighbour")
    assert main([*_RUN, "--replay", run_id, "--db", str(db)]) == 1
    assert "proposer was neighbour" in capsys.readouterr().out
    assert seen == {}


def test_worker_once_runs_one_job_and_records_a_failure(tmp_path, capsys):
    from tradex_execution.brain_ledger import BrainLedger

    db = tmp_path / "b.sqlite"
    assert main(["worker", "--once", "--db", str(db)]) == 0  # nothing queued
    ledger = BrainLedger(db)
    start = ledger.enqueue("start_run", None, {
        "strategy_id": "sma_cross", "proposer": "neighbour", "symbols": ["AAA"],
        "start": "2024-01-01", "end": "2026-12-17",
    })
    broken = ledger.enqueue("run_slice", "run99-nope", {})
    assert main(["worker", "--once", "--db", str(db)]) == 0
    assert ledger.get_job(start).state == "done"
    assert ledger.get_job(broken).state == "pending"  # --once took one job
    (run,) = ledger.list_runs()
    assert ledger.get_job(start).run_id == run["run_id"]
    assert run["config"]["proposer"] == "neighbour"
    assert run["rule_set"]["params"] == {"fast": 5, "slow": 20}
    assert main(["worker", "--once", "--db", str(db)]) == 1
    assert ledger.get_job(broken).state == "failed"
    assert "run99-nope" in ledger.get_job(broken).error
    assert "run_slice run99-nope: KeyError" in capsys.readouterr().out
    ledger.close()


def test_a_starting_worker_fails_a_job_left_running_and_runs_the_next(tmp_path, capsys):
    from tradex_execution.brain_ledger import BrainLedger

    db = tmp_path / "b.sqlite"
    ledger = BrainLedger(db)
    payload = {"strategy_id": "sma_cross", "symbols": ["AAA"], "start": "2024-01-01",
               "end": "2026-12-17"}
    stuck = ledger.enqueue("start_run", None, payload)
    queued = ledger.enqueue("start_run", None, payload)
    ledger.claim_next()  # a worker that died mid-job
    assert main(["worker", "--once", "--db", str(db)]) == 0
    assert (ledger.get_job(stuck).state, ledger.get_job(stuck).error) == (
        "failed", "interrupted: worker restarted")
    assert ledger.get_job(queued).state == "done"
    assert f"{stuck}: interrupted" in capsys.readouterr().out
    ledger.close()


def test_a_second_worker_on_one_ledger_is_refused_and_once_releases_the_lock(tmp_path, capsys):
    import fcntl

    db = tmp_path / "b.sqlite"
    with open(f"{db}.worker.lock", "w") as other:  # another worker holds the ledger
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert main(["worker", "--once", "--db", str(db)]) == 1
        assert "another worker is running on this ledger" in capsys.readouterr().out
    assert main(["worker", "--once", "--db", str(db)]) == 0
    with open(f"{db}.worker.lock", "w") as after:  # --once let it go
        fcntl.flock(after, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_a_worker_that_fails_at_startup_lets_the_lock_go(tmp_path, monkeypatch):
    import fcntl

    def broken(ledger):
        raise RuntimeError("startup failed")

    monkeypatch.setattr(brain_cli, "recover_interrupted", broken)
    db = tmp_path / "b.sqlite"
    with pytest.raises(RuntimeError) as failed:  # the traceback keeps the worker's frame alive
        main(["worker", "--once", "--db", str(db)])
    with open(f"{db}.worker.lock", "w") as after:
        fcntl.flock(after, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert "startup failed" in str(failed.value)


def test_run_takes_the_worker_lock_for_its_lifetime(tmp_path, monkeypatch, capsys):
    import fcntl

    db = tmp_path / "b.sqlite"
    held = []

    def run_brain(*_, **__):
        with open(f"{db}.worker.lock", "w") as probe:  # taken while the run runs
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        held.append(1)
        raise RuntimeError("run failed")

    with open(f"{db}.worker.lock", "w") as other:  # a worker holds the ledger
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert main([*_RUN, "--db", str(db)]) == 1
        assert "another worker is running on this ledger" in capsys.readouterr().out
    monkeypatch.setattr(brain_cli, "run_brain", run_brain)
    with pytest.raises(RuntimeError) as failed:  # the traceback keeps run's frame alive
        main([*_RUN, "--db", str(db)])
    assert held == [1]
    with open(f"{db}.worker.lock", "w") as after:  # a failed run let it go
        fcntl.flock(after, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert "run failed" in str(failed.value)


def test_a_replay_run_is_stored_as_replay_and_no_worker_resumes_it(tmp_path, monkeypatch):
    from tradex_execution.brain_ledger import BrainLedger

    seen = {}

    def run_brain(*_, proposer_label=None, **__):
        seen["label"] = proposer_label
        return "run-x"

    monkeypatch.setattr(brain_cli, "run_brain", run_brain)
    monkeypatch.setattr(brain_cli, "final_validation", lambda *_, **__: None)
    monkeypatch.setattr(brain_cli, "_print_report", lambda *_: None)
    db = tmp_path / "b.sqlite"
    main([*_RUN, "--replay", _model_run(db), "--db", str(db)])
    assert seen["label"] == "replay"
    main([*_RUN, "--db", str(db)])
    assert seen["label"] is None

    monkeypatch.setattr(brain_cli, "get_chat_model", lambda: pytest.fail("model called"))
    ledger = BrainLedger(db)
    job = ledger.enqueue("run_slice", _model_run(db, proposer="replay"), {})
    assert main(["worker", "--once", "--db", str(db)]) == 1
    assert "cannot be resumed by a worker" in ledger.get_job(job).error
    ledger.close()


def test_runs_for_forwards_config_square_off(monkeypatch):
    from tradex_replay.brain import BrainConfig

    captured = []
    monkeypatch.setattr(brain_cli, "make_run_fn", lambda **kw: captured.append(kw) or kw)
    cfg = BrainConfig(
        symbols=("RELIANCE",), timeframe="1d",
        start=date(2024, 1, 1), end=date(2026, 1, 1), square_off=None,
    )
    brain_cli._runs_for(cfg)
    assert len(captured) == 2
    assert all(c["square_off"] is None for c in captured)


def test_replay_mismatch_defaults_legacy_missing_square_off(tmp_path):
    from tradex_domain.rule_set import RuleSet
    from tradex_execution.brain_ledger import BrainLedger
    from tradex_replay.brain import BrainConfig

    db = tmp_path / "b.sqlite"
    ledger = BrainLedger(db)
    seed = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})
    legacy_cfg = {
        "symbols": ["RELIANCE"], "timeframe": "5m",
        "start": "2024-01-01", "end": "2026-01-01",
        "train_days": 365, "slice_days": 95, "holdout_days": 180,
        "capital": "1000000", "max_drawdown": "0.20",
        "min_round_trips": 30, "max_proposals": 2,
        "proposer": "model",
    }
    run_id = ledger.create_run(legacy_cfg, seed)
    original = ledger.get_run(run_id)
    cfg = BrainConfig(symbols=("RELIANCE",), timeframe="5m",
                      start=date(2024, 1, 1), end=date(2026, 1, 1))
    assert brain_cli._replay_mismatch(ledger, original, cfg, seed) is None
    ledger.close()


def test_lake_before_caches_per_symbol_across_subsets(monkeypatch):
    from types import SimpleNamespace

    calls = []

    def fake_load(symbols, timeframe, start, end):
        calls.append((tuple(symbols), start.date(), end.date()))
        return [
            SimpleNamespace(
                instrument=SimpleNamespace(symbol=sym),
                timestamp=datetime(2025, 1, 2, 9, 30),
            )
            for sym in symbols
        ]

    monkeypatch.setattr(brain_cli, "load_bars", fake_load)
    loader = brain_cli._lake_before(date(2025, 6, 1))
    s1 = datetime(2025, 1, 1, 0, 0)
    e1 = datetime(2025, 1, 10, 23, 59)
    out1 = loader(["AAA", "BBB"], "15m", s1, e1)
    assert {b.instrument.symbol for b in out1} == {"AAA", "BBB"}
    assert calls == [(("AAA", "BBB"), date(2025, 1, 1), date(2025, 1, 10))]

    out2 = loader(["AAA", "CCC"], "15m", s1, e1)
    assert {b.instrument.symbol for b in out2} == {"AAA", "CCC"}
    # Only CCC is fetched; AAA is served from per-symbol cache
    assert calls[-1] == (("CCC",), date(2025, 1, 1), date(2025, 1, 10))


def test_select_symbols_prunes_load_bars_universe_in_brain_slice(tmp_path, monkeypatch):
    from datetime import timedelta
    from decimal import Decimal
    from tradex_domain import OHLC, Candle, Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.rule_set import RuleSet
    from tradex_domain.selector import SelectorSpec
    from tradex_domain.value_objects import Price, Quantity
    from tradex_execution.brain_ledger import BrainLedger
    from tradex_replay.backtest import BacktestResult
    from tradex_replay.brain import BrainConfig, run_slice

    start, end = date(2024, 1, 1), date(2025, 10, 1)
    cfg = BrainConfig(
        symbols=("AAA", "BBB", "CCC", "DDD"),
        timeframe="15m",
        start=start,
        end=end,
    )
    seed = RuleSet(
        strategy_id="bracket_breakout",
        params={"lookback": 10, "stop_atr": 1.5, "reward": 2.0, "atr_period": 14},
        selector=SelectorSpec(),
    )
    seen_symbols = []
    px = Price(Decimal("100"))

    def fake_load(symbols, timeframe, lo, hi):
        seen_symbols.append(tuple(symbols))
        bars = []
        d = lo.date()
        while d <= hi.date():
            for sym in symbols:
                bars.append(
                    Candle(
                        instrument=Equity.of("NSE", sym),
                        timeframe=Timeframe.M15,
                        ohlc=OHLC(open=px, high=px, low=px, close=px),
                        volume=Quantity(Decimal(100)),
                        timestamp=datetime.combine(d, datetime.min.time()) + timedelta(hours=9, minutes=30),
                    )
                )
            d += timedelta(days=1)
        return bars

    def fake_run(_rs, bars, warmup=()):
        return BacktestResult(
            total_return=0.0, sharpe=0.0, max_drawdown=0.0,
            num_trades=0, equity_curve=[1_000_000.0] * (len(bars) + 1),
        )

    ledger = BrainLedger(tmp_path / "b.sqlite")
    run_id = ledger.create_run({"proposer": "neighbour", "symbols": list(cfg.symbols), "timeframe": "15m", "start": start.isoformat(), "end": end.isoformat(), "train_days": 365, "slice_days": 95, "holdout_days": 180, "capital": "1000000", "max_drawdown": "0.20", "min_round_trips": 30, "max_proposals": 2}, seed)
    run_slice(
        ledger,
        run_id,
        config=cfg,
        load_bars=fake_load,
        run_fn=fake_run,
        proposer=lambda _ctx: [],
        select_symbols=lambda _rs, _pool, _s, _e: ["AAA", "CCC"],
    )
    ledger.close()
    assert seen_symbols == [("AAA", "CCC")]

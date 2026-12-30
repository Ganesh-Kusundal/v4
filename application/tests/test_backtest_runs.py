"""The canonical backtest run service runs only the requested window.

Warmup bars feed indicator and strategy state, but they are not trades, marks,
benchmarks or day counts. These tests pin that boundary at the service, plus the
first-bar indicator value a naive trim would lose.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from tradex_application.backtest_runs import (
    BacktestRunService,
    BacktestRunSpec,
)
from tradex_domain import make_candle
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity

_INSTRUMENT = Equity.of("NSE", "TEST")
_TF = Timeframe.M5
_WARMUP_DAY = date(2026, 6, 1)
_WINDOW_DAY = date(2026, 6, 2)


@pytest.mark.parametrize("strategy_id, class_name", [
    ("sma_cross", "SmaCrossStrategy"),
    ("mean_reversion", "MeanReversionStrategy"),
    ("bracket_breakout", "BracketBreakoutStrategy"),
])
def test_public_strategy_factory_builds_registered_strategies(strategy_id, class_name):
    from tradex_application.backtest_runs import STRATEGY_DEFAULTS, default_strategy_factory

    strategy = default_strategy_factory(
        strategy_id, _INSTRUMENT, dict(STRATEGY_DEFAULTS[strategy_id])
    )
    assert type(strategy).__name__ == class_name
    assert strategy.strategy_id == f"{strategy_id}_chart"


def test_public_strategy_factory_rejects_unknown_strategy():
    from tradex_application.backtest_runs import default_strategy_factory

    with pytest.raises(ValueError, match="unknown strategy"):
        default_strategy_factory("unknown", _INSTRUMENT, {})


def _candle(
    day: date,
    hour: int,
    minute: int,
    close: float,
    *,
    open_: float | None = None,
    high: float | None = None,
    low: float | None = None,
) -> Any:
    open_price = close if open_ is None else open_
    return make_candle(
        _INSTRUMENT,
        _TF,
        open=open_price,
        high=close if high is None else high,
        low=close if low is None else low,
        close=close,
        volume=1_000,
        timestamp=datetime(day.year, day.month, day.day, hour, minute),
    )


def _engine_factory(initial_capital: Any = None) -> Any:
    from tradex_execution.fees import FeeCalculator
    from tradex_execution.risk import RiskManager
    from tradex_execution.slippage import PercentageSlippageModel
    from tradex_replay.backtest import BacktestEngine

    risk = RiskManager(allow_short=True)
    risk.fail_closed_cash = True
    return BacktestEngine(
        initial_capital=int(initial_capital or 100_000),
        fee_calculator=FeeCalculator(),
        slippage_model=PercentageSlippageModel(Decimal("0.0005")),
        risk_manager=risk,
    )


class _Loader:
    def __init__(self, candles: list[Any]) -> None:
        self.candles = candles
        self.calls: list[tuple[Any, Any, datetime, datetime]] = []

    def __call__(
        self, instrument: Any, timeframe: Any, start: datetime, end: datetime
    ) -> list[Any]:
        self.calls.append((instrument, timeframe, start, end))
        return list(self.candles)


class _Service:
    def __init__(self, candles: list[Any], *, warmup: timedelta = timedelta(days=1)) -> None:
        self.loader = _Loader(candles)
        self.warmup = warmup
        self.service = BacktestRunService(
            loader=self.loader,
            engine_factory=_engine_factory,
        )

    def run(self, **overrides: Any) -> Any:
        start = datetime.combine(_WINDOW_DAY, datetime.min.time())
        end = datetime.combine(_WINDOW_DAY + timedelta(days=1), datetime.min.time())
        fields: dict[str, Any] = {
            "instrument": _INSTRUMENT,
            "timeframe": _TF,
            "start": start,
            "end": end,
            "strategy_id": "sma_cross",
            "params": {"fast": 2, "slow": 3},
            "initial_capital": 100_000,
            "warmup": self.warmup,
        }
        fields.update(overrides)
        return self.service.run(BacktestRunSpec(**fields))


def _warmup_candles() -> list[Any]:
    # 09:15 10, 09:20 10, 09:25 12, 09:30 12: a crossover on the warmup day
    # that would have entered at the 09:30 open if warmup bars traded.
    return [
        _candle(_WARMUP_DAY, 9, 15, 10),
        _candle(_WARMUP_DAY, 9, 20, 10),
        _candle(_WARMUP_DAY, 9, 25, 12),
        _candle(_WARMUP_DAY, 9, 30, 12),
    ]


def _window_candles() -> list[Any]:
    # The same shape on the requested day: the golden SMA values on the first
    # requested bar are fast = (12 + 10) / 2 = 11 and slow = (12 + 12 + 10) / 3.
    return [
        _candle(_WINDOW_DAY, 9, 15, 10),
        _candle(_WINDOW_DAY, 9, 20, 10),
        _candle(_WINDOW_DAY, 9, 25, 12),
        _candle(_WINDOW_DAY, 9, 30, 12),
    ]


def test_only_requested_window_is_reported() -> None:
    candles = _warmup_candles() + _window_candles()
    runner = _Service(candles)

    output = runner.run()

    start = datetime.combine(_WINDOW_DAY, datetime.min.time())
    end = datetime.combine(_WINDOW_DAY + timedelta(days=1), datetime.min.time())
    assert runner.loader.calls == [(_INSTRUMENT, _TF, start - timedelta(days=1), end)]
    assert output.bars_used == len(_window_candles())
    assert output.warmup_bars == len(_warmup_candles())
    assert output.window_start == start
    assert output.source == "datalake"
    assert [c.timestamp for c in output.window_candles] == [
        c.timestamp for c in _window_candles()
    ]

    first_window = output.window_candles[0].timestamp
    assert output.result.fills, "the warmed run should trade in the window"
    assert all(f["time"] >= first_window for f in output.result.fills)
    assert all(f["time"].date() == _WINDOW_DAY for f in output.result.fills)
    assert all(s.timestamp >= first_window for s in output.result.trades)

    # Seed + one mark per requested bar, never per warmup bar.
    assert len(output.result.equity_curve) == len(output.window_candles) + 1

    # What the report builder sees is the requested window only: the benchmark
    # and equity curves line up on those timestamps and count.
    closes = [float(c.ohlc.close.value) for c in output.window_candles]
    assert len(closes) == len(_window_candles())
    assert all(c.timestamp < first_window for c in _warmup_candles())


def test_warmup_primes_indicator_on_first_requested_bar() -> None:
    runner = _Service(_warmup_candles() + _window_candles())

    output = runner.run()

    first_window = output.window_candles[0].timestamp
    signals_at_open = [s for s in output.result.trades if s.timestamp == first_window]
    assert [s.reason for s in signals_at_open] == ["sma_cross_down"]


def test_cagr_span_uses_requested_window_not_warmup() -> None:
    from tradex_analytics.reports import cagr

    # 40-day window ending long after a one-day warmup. The first window bar
    # crosses up (fast=1, slow=2) and the last mark records the move.
    warmup = [
        _candle(date(2026, 1, 1), 9, 15, 100),
        _candle(date(2026, 1, 1), 9, 20, 100),
    ]
    window = [
        _candle(date(2026, 1, 2), 9, 15, 110),
        _candle(date(2026, 1, 2), 9, 20, 110, open_=110),
        _candle(date(2026, 2, 11), 9, 15, 120),
    ]
    runner = _Service(warmup + window, warmup=timedelta(days=1))
    spec_overrides = {
        "params": {"fast": 1, "slow": 2},
        "start": datetime(2026, 1, 2),
        "end": datetime(2026, 2, 12),
    }
    output = runner.service.run(
        BacktestRunSpec(
            instrument=_INSTRUMENT,
            timeframe=_TF,
            start=spec_overrides["start"],
            end=spec_overrides["end"],
            strategy_id="sma_cross",
            params=spec_overrides["params"],
            initial_capital=100_000,
            warmup=timedelta(days=1),
        )
    )
    assert output.result.total_return > 0
    window_span = (
        output.window_candles[-1].timestamp - output.window_candles[0].timestamp
    ).total_seconds() / 86400
    all_span = (
        (warmup + window)[-1].timestamp - (warmup + window)[0].timestamp
    ).total_seconds() / 86400
    assert window_span == 40.0
    assert all_span == 41.0
    assert cagr(output.result.total_return, window_span) != cagr(
        output.result.total_return, all_span
    )


def test_open_at_day_end_ignores_warmup() -> None:
    from tradex_analytics import days_open_at_close

    # The warmup day ends at 09:30 while holding a position from its warmup
    # signal; the requested day is squared off at 15:00.
    warmup = _warmup_candles()
    window = [
        _candle(_WINDOW_DAY, 9, 15, 10),
        _candle(_WINDOW_DAY, 9, 20, 10),
        _candle(_WINDOW_DAY, 9, 25, 12),
        _candle(_WINDOW_DAY, 9, 30, 12),
        _candle(_WINDOW_DAY, 14, 55, 12),
        _candle(_WINDOW_DAY, 15, 0, 12),
    ]
    output = _Service(warmup + window).run(
        params={
            "fast": 2,
            "slow": 3,
            "square_off_time": "15:00",
        }
    )

    assert output.square_off_applied is True
    assert all(f["time"].date() == _WINDOW_DAY for f in output.result.fills)
    assert (
        days_open_at_close(
            output.result.fills,
            [c.timestamp for c in output.window_candles],
        )
        == 0
    )


def test_bracket_position_from_warmup_does_not_hold_the_window() -> None:
    # Warmup breaks out on its third bar, which would leave _position set.
    warmup = [
        _candle(_WARMUP_DAY, 9, 15, 100, high=101, low=99),
        _candle(_WARMUP_DAY, 9, 20, 100, high=101, low=99),
        _candle(_WARMUP_DAY, 9, 25, 110, high=111, low=109),
    ]
    window = [
        _candle(_WINDOW_DAY, 9, 15, 120, high=121, low=119),
        _candle(_WINDOW_DAY, 9, 20, 120, high=121, low=119),
    ]
    output = _Service(warmup + window).run(
        strategy_id="bracket_breakout",
        params={"lookback": 2, "atr_period": 2, "stop_atr": 1.0, "reward": 2.0},
    )

    first_window = output.window_candles[0].timestamp
    entries = [s for s in output.result.trades if s.timestamp == first_window]
    assert [s.reason for s in entries] == ["breakout_up"]


def test_empty_requested_window_raises_no_bars_even_with_warmup() -> None:
    from tradex_application.backtest_runs import BacktestNoBarsError

    runner = _Service(_warmup_candles())
    with pytest.raises(BacktestNoBarsError):
        runner.run()


def _effective(**overrides: Any) -> Any:
    from tradex_application.backtest_runs import build_effective_run_spec

    fields: dict[str, Any] = {
        "mode": "backtested",
        "universe": ("NSE:TEST",),
        "strategy_id": "sma_cross",
        "params": {},
        "interval": "D",
        "start": datetime.combine(_WINDOW_DAY, datetime.min.time()),
        "end": datetime.combine(_WINDOW_DAY + timedelta(days=1), datetime.min.time()),
        "window_days": None,
        "as_of": None,
        "initial_capital": 100_000,
        "sizing": {},
        "risk": None,
        "fill_model": "simulated",
        "screen": None,
        "scan": None,
    }
    fields.update(overrides)
    return build_effective_run_spec(**fields)


def test_effective_spec_hash_normalises_defaults_and_key_order() -> None:
    from tradex_application.backtest_runs import effective_spec_hash

    base = effective_spec_hash(_effective())
    assert effective_spec_hash(
        _effective(params={"slow": 20, "fast": 5})
    ) == base
    assert effective_spec_hash(
        _effective(params={"fast": 5, "slow": 20})
    ) == base
    assert effective_spec_hash(_effective(interval="1d")) == base
    assert effective_spec_hash(
        _effective(params={"fast": 6, "slow": 20})
    ) != base
    assert effective_spec_hash(
        _effective(
            strategy_id="bracket_breakout",
            params={"lookback": 5},
        )
    ) != effective_spec_hash(
        _effective(
            strategy_id="bracket_breakout",
            params={"lookback": 6},
        )
    )


def test_effective_spec_hash_includes_normalised_square_off() -> None:
    from tradex_application.backtest_runs import effective_spec_hash

    early = _effective(
        interval="5m",
        params={"fast": 5, "slow": 20, "square_off_time": "14:00"},
    )
    late = _effective(
        interval="5m",
        params={"fast": 5, "slow": 20, "square_off_time": "15:00"},
    )
    none = _effective(interval="5m", params={"fast": 5, "slow": 20})
    assert early.params["square_off_time"] == "14:00"
    assert len({effective_spec_hash(early), effective_spec_hash(late),
                effective_spec_hash(none)}) == 3


def test_effective_spec_round_trips_and_reproduces_the_run() -> None:
    from tradex_application.backtest_runs import (
        BacktestRunService,
        EffectiveRunSpec,
        effective_spec_hash,
    )

    spec = _effective(
        params={"fast": 2, "slow": 3},
        start=datetime.combine(_WINDOW_DAY, datetime.min.time()),
        end=datetime.combine(_WINDOW_DAY + timedelta(days=1), datetime.min.time()),
    )
    payload = spec.to_dict()
    rebuilt = EffectiveRunSpec.from_dict(payload)
    assert rebuilt == spec
    assert rebuilt.to_dict() == payload
    assert effective_spec_hash(rebuilt) == effective_spec_hash(spec)

    loader = _Loader(_warmup_candles() + _window_candles())
    service = BacktestRunService(loader=loader, engine_factory=_engine_factory)
    first = service.run(spec)
    second = service.run(rebuilt)
    assert first.window_candles == second.window_candles
    assert first.result.equity_curve == second.result.equity_curve
    assert all(f.get("rejected") or f.get("order_id") for f in first.result.fills)
    assert all(f.get("rejected") or f.get("order_id") for f in second.result.fills)
    assert [{k: v for k, v in f.items() if k != "order_id"} for f in first.result.fills] == [
        {k: v for k, v in f.items() if k != "order_id"} for f in second.result.fills
    ]
    assert first.result.trades == second.result.trades


def test_backtest_keeps_the_callers_universe_order() -> None:
    """A backtest runs universe[0]; sorting would silently swap the instrument."""
    spec = _effective(universe=("NSE:TCS", "NSE:INFY", "NSE:TCS"))
    assert spec.universe == ("NSE:TCS", "NSE:INFY")
    assert spec.spec_hash() != _effective(universe=("NSE:INFY", "NSE:TCS")).spec_hash()
    screened = _effective(mode="screened", universe=("NSE:TCS", "NSE:INFY"))
    assert screened.universe == ("NSE:INFY", "NSE:TCS")


def test_empty_risk_means_unbounded_and_a_misspelled_limit_is_refused() -> None:
    from tradex_application.backtest_runs import risk_limits_from_mapping

    assert risk_limits_from_mapping({}) == risk_limits_from_mapping(None)
    with pytest.raises(ValueError, match="unknown limit"):
        risk_limits_from_mapping({"max_gross_exposur": 1})


def test_warmup_covers_the_longest_lookback_in_sessions() -> None:
    from tradex_application.backtest_runs import warmup_for

    # Daily SMA(20): 45 calendar days is at least 30 sessions.
    assert warmup_for("sma_cross", {}, Timeframe.D1) == timedelta(days=45)
    assert warmup_for("sma_cross", {"slow": 200}, Timeframe.D1).days >= 400
    # 5m bars: 75 a session, so one session back, padded over a long weekend.
    assert warmup_for("sma_cross", {}, Timeframe.M5) == timedelta(days=7)
    # A size is not a lookback: the warm-up is capped, not 200,005 days of daily bars.
    capped = warmup_for("sma_cross", {"quantity": 100000}, Timeframe.D1)
    assert capped == timedelta(days=500 * 2 + 5)
    assert _effective().warmup_days == 45


def test_a_bar_stamped_exactly_at_the_window_end_is_in_the_run() -> None:
    candles = _warmup_candles() + _window_candles()
    last = candles[-1].timestamp
    runner = _Service(candles)
    output = runner.run(end=last)
    assert output.window_candles[-1].timestamp == last


def test_derived_strategy_tables_match_the_literal_tables():
    from tradex_application.backtest_runs import STRATEGY_FACTORIES, STRATEGY_PARAM_TYPES

    assert STRATEGY_PARAM_TYPES == {
        "fast": "int",
        "slow": "int",
        "period": "int",
        "lookback": "int",
        "atr_period": "int",
        "stop_atr": "float",
        "reward": "float",
        "capital_per_stock": "float",
        "size_pct": "float",
        "max_daily_loss_pct": "float",
    }
    assert list(STRATEGY_FACTORIES.items()) == [
        ("sma_cross", "sma_cross.SmaCrossStrategy"),
        ("mean_reversion", "mean_reversion.MeanReversionStrategy"),
        ("bracket_breakout", "bracket_breakout.BracketBreakoutStrategy"),
        ("ema_cross_long", "ema_cross_long.EmaCrossLongStrategy"),
        ("halftrend_momentum", "halftrend_momentum.HalfTrendMomentumStrategy"),
    ]


def test_a_parameter_name_never_has_two_types():
    from tradex_application.backtest_runs import STRATEGIES

    types: dict[str, set[type]] = {}
    for entry in STRATEGIES.values():
        for name, default in entry.defaults.items():
            types.setdefault(name, set()).add(type(default))
    assert {name: kinds for name, kinds in types.items() if len(kinds) > 1} == {}


@pytest.mark.parametrize(("overrides", "named"), [
    ({"fill_model": "x"}, "'x'"),
    ({"sizing": {"risk_pct": 1}}, "risk_pct"),
    ({"sizing": {"risk_fraction": 0}}, "risk_fraction"),
    ({"sizing": {"max_order_value": "lots"}}, "max_order_value"),
])
def test_a_setting_that_would_be_ignored_is_refused(overrides, named) -> None:
    with pytest.raises(ValueError, match=named):
        _effective(**overrides)


def test_the_stress_fill_model_reaches_the_engine() -> None:
    from tradex_application.backtest_runs import _engine_limits

    assert _engine_limits(_effective(fill_model="stress"))["execution_policy"] == "stress"
    assert "execution_policy" not in _engine_limits(_effective(fill_model="simulated"))

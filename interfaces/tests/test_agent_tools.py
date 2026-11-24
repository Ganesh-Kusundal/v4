"""Agent tools: JSON-safe wrappers over the deterministic backtest core."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_interfaces.agent.tools import (
    backtest,
    bars_to_records,
    list_strategies,
    market_history,
    run_backtest,
)

_INST = Equity.of("NSE", "TEST")
_T0 = datetime(2026, 1, 1, 9, 15, tzinfo=UTC)


def _candle(i: int, o: float) -> Candle:
    p = Price(Decimal(str(o)))
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(Decimal("1000")),
        timestamp=_T0 + timedelta(minutes=i),
    )


class _BuyAndHold:
    strategy_id = "hold"
    version = "1.0.0"

    def __init__(self) -> None:
        self.signals: list[Signal] = []
        self._done = False

    @property
    def instruments(self):
        return [_INST.instrument_id]

    def on_start(self, context) -> None:
        return None

    def on_stop(self, context) -> None:
        return None

    def on_quote(self, context, quote):
        return None

    def on_depth(self, context, depth):
        return None

    def on_fill(self, context, fill) -> None:
        return None

    def on_event(self, event) -> None:
        return None

    def on_bar(self, context, candle):
        if self._done:
            return None
        self._done = True
        self.signals.append(
            Signal(
                instrument=_INST,
                direction=OrderSide.BUY,
                strength=1.0,
                reason="entry",
                quantity=Quantity(Decimal("10")),
                metadata={},
                timestamp=candle.timestamp,
            )
        )
        return None


def _run() -> dict:
    candles = [_candle(i, p) for i, p in enumerate([100, 100, 120, 90, 130])]
    return run_backtest(_BuyAndHold(), candles, config={"initial_capital": 100000})


def test_run_backtest_is_json_safe_and_has_metrics() -> None:
    result = _run()
    json.dumps(result)  # must not raise
    required = {"metrics", "equity_curve", "drawdown_episodes", "as_of", "source"}
    assert required.issubset(result.keys())
    assert result["source"] == "backtest"
    assert "correlation_id" not in result  # only echoed when provided
    assert "total_return" in result["metrics"]
    assert "ulcer_index" in result["metrics"]


def test_bars_to_records_are_json_safe() -> None:
    candles = [_candle(0, 100), _candle(1, 101)]
    records = bars_to_records(candles)
    assert records[0]["open"] == 100.0
    assert "timestamp" in records[0]
    json.dumps(records)


def test_result_to_dict_includes_drawdown_episodes() -> None:
    result = _run()
    assert isinstance(result["drawdown_episodes"], list)


def test_backtest_rejects_unknown_strategy() -> None:
    with pytest.raises(ValueError, match="unknown strategy"):
        backtest(
            strategy="does_not_exist",
            symbol="RELIANCE",
            start="2026-01-01",
            end="2026-01-05",
        )


def test_list_strategies_returns_list() -> None:
    assert isinstance(list_strategies(), list)


def test_backtest_rejects_invalid_exchange() -> None:
    with pytest.raises(ValueError, match="exchange|invalid"):
        backtest(
            strategy="trend_follower",
            symbol="RELIANCE",
            exchange="NOPE",
            start="2026-01-01",
            end="2026-01-05",
        )


def test_backtest_rejects_invalid_interval() -> None:
    with pytest.raises(ValueError, match="interval|invalid"):
        backtest(
            strategy="trend_follower",
            symbol="RELIANCE",
            interval="2m",
            start="2026-01-01",
            end="2026-01-05",
        )


def test_backtest_rejects_invalid_date() -> None:
    with pytest.raises(ValueError, match="start|end|date|invalid"):
        backtest(
            strategy="trend_follower",
            symbol="RELIANCE",
            start="not-a-date",
            end="2026-01-05",
        )


def test_backtest_rejects_invalid_symbol() -> None:
    with pytest.raises(ValueError, match="symbol|invalid"):
        backtest(
            strategy="trend_follower",
            symbol="",
            start="2026-01-01",
            end="2026-01-05",
        )


def test_market_history_returns_json_safe_shape(monkeypatch) -> None:
    from tradex_market_data.window_loader import MarketSource, MarketWindow

    candles = [_candle(0, 100), _candle(1, 101)]
    window = MarketWindow(
        instrument=_INST,
        timeframe=Timeframe.M1,
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 1, 2, tzinfo=UTC),
        candles=tuple(candles),
        source=MarketSource.DATALAKE,
    )

    class _Loader:
        def load(self, instrument, timeframe, start, end, *, allow_broker=False):
            return window

    monkeypatch.setattr("tradex_interfaces.agent.tools.MarketWindowLoader", lambda: _Loader())

    result = market_history(
        symbol="TEST",
        exchange="NSE",
        interval="1m",
        start="2026-01-01T00:00:00+00:00",
        end="2026-01-02T00:00:00+00:00",
    )
    json.dumps(result)
    assert result["symbol"] == "TEST"
    assert result["exchange"] == "NSE"
    assert result["interval"] == "1m"
    assert result["start"] == "2026-01-01T00:00:00+00:00"
    assert result["end"] == "2026-01-02T00:00:00+00:00"
    assert result["source"] == "datalake"
    assert result["count"] == 2
    assert isinstance(result["bars"], list)
    assert len(result["bars"]) == 2
    assert result["bars"][0]["open"] == 100.0
    assert "timestamp" in result["bars"][0]
    assert "as_of" in result


def test_market_history_rejects_unknown_interval() -> None:
    with pytest.raises(ValueError, match="interval|invalid|unknown"):
        market_history(
            symbol="RELIANCE",
            exchange="NSE",
            interval="bogus",
            start="2026-01-01",
            end="2026-01-02",
        )


def test_market_history_rejects_invalid_symbol() -> None:
    with pytest.raises(ValueError, match="symbol|invalid"):
        market_history(
            symbol="",
            exchange="NSE",
            interval="1D",
            start="2026-01-01",
            end="2026-01-02",
        )


def test_market_history_echoes_correlation_id(monkeypatch) -> None:
    from tradex_market_data.window_loader import MarketSource, MarketWindow

    candles = [_candle(0, 100)]
    window = MarketWindow(
        instrument=_INST,
        timeframe=Timeframe.M1,
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 1, 2, tzinfo=UTC),
        candles=tuple(candles),
        source=MarketSource.DATALAKE,
    )

    class _Loader:
        def load(self, instrument, timeframe, start, end, *, allow_broker=False):
            return window

    monkeypatch.setattr("tradex_interfaces.agent.tools.MarketWindowLoader", lambda: _Loader())
    result = market_history(
        symbol="TEST",
        exchange="NSE",
        interval="1m",
        start="2026-01-01T00:00:00+00:00",
        end="2026-01-02T00:00:00+00:00",
        correlation_id="corr-mh-1",
    )
    assert result["correlation_id"] == "corr-mh-1"
    assert result["source"] == "datalake"
    assert "as_of" in result


class _BuyThenSell:
    """One entry at the first bar, one exit at the third: two fills, one trip.

    Exists because ``num_trades`` counts fills and the round-trip count is a
    different number; a tool that prints only the first invites the model to
    report double the trades.
    """

    strategy_id = "buy_then_sell"
    version = "1.0.0"

    def __init__(self) -> None:
        self._calls = 0

    @property
    def instruments(self):
        return [_INST.instrument_id]

    def on_start(self, context) -> None:
        return None

    def on_stop(self, context) -> None:
        return None

    def on_quote(self, context, quote):
        return None

    def on_depth(self, context, depth):
        return None

    def on_fill(self, context, fill) -> None:
        return None

    def on_event(self, event) -> None:
        return None

    def on_bar(self, context, candle):
        self._calls += 1
        if self._calls == 1:
            side = OrderSide.BUY
        elif self._calls == 3:
            side = OrderSide.SELL
        else:
            return None
        return Signal(
            instrument=_INST,
            direction=side,
            strength=1.0,
            reason="scripted",
            quantity=Quantity(Decimal("10")),
            metadata={},
            timestamp=candle.timestamp,
        )


def test_a_single_symbol_backtest_names_round_trips_beside_fills() -> None:
    candles = [_candle(i, p) for i, p in enumerate([100, 100, 100, 120, 120, 130])]
    result = run_backtest(_BuyThenSell(), candles, config={"initial_capital": 100000})
    assert result["metrics"]["num_trades"] == 2
    assert result["metrics"]["num_round_trips"] == 1
    assert len(result["trades"]) == 1
    assert result["trades"][0]["side"] == "LONG"
    json.dumps(result)


def _loader_with(n: int):
    from tradex_market_data.window_loader import MarketSource, MarketWindow

    candles = [_candle(i, 100 + i) for i in range(n)]
    window = MarketWindow(
        instrument=_INST,
        timeframe=Timeframe.M1,
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 1, 2, tzinfo=UTC),
        candles=tuple(candles),
        source=MarketSource.DATALAKE,
    )

    class _Loader:
        def load(self, instrument, timeframe, start, end, *, allow_broker=False):
            return window

    return lambda: _Loader()


def test_market_history_reports_truncation_instead_of_silently_cutting(monkeypatch) -> None:
    monkeypatch.setattr("tradex_interfaces.agent.tools.MarketWindowLoader", _loader_with(300))
    out = market_history(
        symbol="TEST",
        exchange="NSE",
        interval="1m",
        start="2026-01-01",
        end="2026-01-02",
        limit=100,
    )
    assert out["count"] == 100
    assert out["total"] == 300
    assert out["truncated"] is True
    # as_of is the last bar RETURNED, not the last one available
    assert out["as_of"] == out["bars"][-1]["timestamp"]


def test_an_empty_window_reports_no_as_of(monkeypatch) -> None:
    monkeypatch.setattr("tradex_interfaces.agent.tools.MarketWindowLoader", _loader_with(0))
    out = market_history(
        symbol="TEST",
        exchange="NSE",
        interval="1m",
        start="2026-01-01",
        end="2026-01-02",
    )
    assert out["count"] == 0
    assert out["truncated"] is False
    assert "as_of" not in out


def test_run_backtest_echoes_correlation_id() -> None:
    candles = [_candle(i, p) for i, p in enumerate([100, 101, 102])]
    result = run_backtest(
        _BuyAndHold(),
        candles,
        config={"initial_capital": 100000},
        correlation_id="corr-bt-1",
    )
    assert result["correlation_id"] == "corr-bt-1"
    assert result["source"] == "backtest"
    assert "as_of" in result

"""Increment 4c regressions (Finding 11): protection is conserved until filled.

A triggered protective exit used to shrink/remove its bracket *before*
``engine.submit``: a rejected exit left the position naked, a zero-fill exit
left it naked, and a partial fill's continuation dropped the original
stop/target levels. Protection now shrinks only by confirmed filled
quantity, is restored whole on rejection/zero-fill, and a partial
continuation keeps the original levels.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.risk import RiskManager
from tradex_replay.backtest import BacktestEngine

_INST = Equity.of("NSE", "TEST")
_T0 = datetime(2026, 7, 1, 9, 15)


def _candle(i: int, o: float, h: float, low: float, c: float, v: float) -> Candle:
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(Decimal(str(o))),
            high=Price(Decimal(str(h))),
            low=Price(Decimal(str(low))),
            close=Price(Decimal(str(c))),
        ),
        volume=Quantity(Decimal(str(v))),
        timestamp=_T0 + timedelta(minutes=i),
    )


class _OneShotBuy:
    """Records one BUY of *qty* on the first bar (bridge path)."""

    strategy_id = "protect-test"
    version = "1.0.0"

    def __init__(self, quantity: int, metadata: dict) -> None:
        self.quantity = quantity
        self.metadata = metadata
        self.signals: list[Signal] = []
        self._done = False

    def on_start(self, context: object) -> None:
        return None

    def on_stop(self) -> None:
        return None

    def on_quote(self, context: object, quote: object) -> None:
        return None

    def on_depth(self, context: object, depth: object) -> None:
        return None

    def on_fill(self, context: object, fill: object) -> None:
        return None

    def on_event(self, event: object) -> None:
        return None

    def on_bar(self, context: object, bar: Candle) -> None:
        if self._done:
            return None
        self._done = True
        self.signals.append(
            Signal(
                instrument=_INST,
                direction=OrderSide.BUY,
                strength=1.0,
                reason="entry",
                quantity=Quantity(Decimal(str(self.quantity))),
                metadata=dict(self.metadata),
                timestamp=bar.timestamp,
            )
        )
        return None


_META = {
    "stop_loss_price": Decimal("95"),
    "target_price": Decimal("120"),
}


def _entry_candles() -> list[Candle]:
    # bar0 decide; bar1 enter @100; bar2 pierces the 95 stop (low 90).
    return [
        _candle(0, 100, 100.5, 99.5, 100, 1000),
        _candle(1, 100, 101, 99, 100, 1000),
        _candle(2, 100, 101, 90, 95, 1000),
    ]


def _sells(result) -> list[dict]:
    return [f for f in result.fills if f["side"] == "SELL"]


class _RefuseFirstSell(RiskManager):
    """Refuses exactly the first SELL, so the protective exit is rejected once."""

    refused = False

    def check(self, request, **kwargs):
        if request.side is OrderSide.SELL and not self.refused:
            self.refused = True
            return False
        return super().check(request, **kwargs)


def test_rejected_protective_exit_restores_protection() -> None:
    """The stop-out submit is risk-rejected; the position must stay protected
    and exit on a later pierce instead of being left naked (Finding 11)."""
    # The protective exit at bar2 is refused; bar3 still pierces the stop, so
    # a still-armed bracket must produce the exit then.
    risk = _RefuseFirstSell()
    candles = _entry_candles() + [
        _candle(3, 95, 96, 90, 93, 1000),
        _candle(4, 93, 94, 92, 93, 1000),
    ]
    result = BacktestEngine(risk_manager=risk).run(_OneShotBuy(10, _META), candles)

    rejected = [f for f in result.fills if f.get("rejected")]
    assert rejected, "fixture never produced the rejected protective exit"
    sells = [f for f in _sells(result) if not f.get("rejected")]
    assert len(sells) == 1, "protection was not restored after the rejected exit"
    assert sells[0]["qty"] == pytest.approx(10.0)
    # Flat at the end: the restored protection actually closed the position.
    assert result.end_positions == [] or all(
        p["quantity"] == 0 for p in result.end_positions
    )


def test_zero_fill_protective_exit_restores_protection() -> None:
    """A zero-liquidity exit bar fills nothing; protection must survive to
    the next pierce bar where liquidity returned (Finding 11)."""
    candles = _entry_candles() + [
        # bar3: still through the stop, but zero volume -> no fill.
        _candle(3, 95, 96, 90, 93, 0),
        # bar4: pierce again with liquidity -> the exit must fire here.
        _candle(4, 93, 94, 90, 92, 1000),
        _candle(5, 92, 93, 91, 92, 1000),
    ]
    engine = BacktestEngine(partial_fills=True, max_fill_fraction=Decimal("0.25"))
    result = engine.run(_OneShotBuy(10, _META), candles)

    sells = _sells(result)
    assert sells, "protection was lost after the zero-fill exit"
    assert sum(s["qty"] for s in sells) == pytest.approx(10.0)
    assert all(s["qty"] > 0 for s in sells)


def test_partial_protective_fill_continuation_keeps_original_levels() -> None:
    """A partial protective fill leaves the remainder protected by the
    ORIGINAL stop/target — the continuation record must carry them, and the
    remainder must not be stranded unprotected (Finding 11)."""
    candles = _entry_candles() + [
        _candle(3, 95, 96, 94, 95, 1000),
        _candle(4, 95, 96, 94, 95, 1000),
        _candle(5, 95, 96, 94, 95, 1000),
    ]
    engine = BacktestEngine(partial_fills=True, max_fill_fraction=Decimal("0.25"))
    result = engine.run(_OneShotBuy(40, _META), candles)

    sells = _sells(result)
    assert sells, "protective exit never fired"
    assert sum(s["qty"] for s in sells) == pytest.approx(40.0)
    # Every protective fill — first partial and every remainder chase —
    # carries the original bracket levels, not None.
    for sell in sells:
        assert sell["stop"] == pytest.approx(95.0), sell
        assert sell["target"] == pytest.approx(120.0), sell


def test_full_protective_fill_unchanged() -> None:
    """Control: with no rejection/partial, the exit still fires once, whole."""
    candles = _entry_candles() + [_candle(3, 95, 96, 94, 95, 1000)]
    result = BacktestEngine().run(_OneShotBuy(10, _META), candles)
    sells = _sells(result)
    assert len(sells) == 1
    assert sells[0]["qty"] == pytest.approx(10.0)
    assert sells[0]["stop"] == pytest.approx(95.0)
    assert sells[0]["target"] == pytest.approx(120.0)

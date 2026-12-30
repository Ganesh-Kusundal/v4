"""Net-of-fees per-order cost attribution for round_trips_from_fills and BacktestResult."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from tradex_analytics import compute_statistics, round_trips_from_fills
from tradex_domain.enums import OrderSide, OrderType, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import CorrelationId, Price, Quantity

_INST = Equity.of("NSE", "TEST")
_T0 = datetime(2026, 10, 1, 9, 15, tzinfo=UTC)


def _fill(
    minute: int,
    side: str,
    qty: float,
    price: float,
    *,
    order_id: str | None = None,
    fee: float | None = None,
    rejected: bool = False,
    instrument: str = "NSE:TEST",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "time": _T0 + timedelta(minutes=minute),
        "instrument": instrument,
        "side": side,
        "qty": qty,
        "price": price,
        "rejected": rejected,
    }
    if order_id is not None:
        row["order_id"] = order_id
    if fee is not None:
        row["fee"] = fee
    return row


def test_round_trips_from_fills_applies_per_fill_fees_to_net_pnl() -> None:
    fills = [
        _fill(0, "BUY", 10.0, 100.0, order_id="e1", fee=15.0),
        _fill(5, "SELL", 10.0, 102.0, order_id="x1", fee=15.0),
    ]

    trips = round_trips_from_fills(fills)

    assert len(trips) == 1
    trip = trips[0]
    assert trip.gross_pnl == Decimal("20.00")
    assert trip.costs == Decimal("30.00")
    assert trip.net_pnl == Decimal("-10.00")

    stats = compute_statistics(trips)
    assert stats.expectancy == Decimal("-10.00")
    assert stats.win_rate == 0.0
    assert stats.profit_factor == 0.0
    assert stats.total_costs == Decimal("30.00")


def test_compute_statistics_profit_factor_is_net_of_fees() -> None:
    # Trade 1: gross +50, fees 10 -> net +40.
    # Trade 2: gross +20, fees 30 -> net -10 (gross winner flipped to net loser).
    # Trade 3: gross -10, fees 30 -> net -40.
    # Net wins = 40, net losses = 50 -> net profit_factor = 0.8 (gross would be 70/10 = 7.0).
    fills = [
        _fill(0, "BUY", 10.0, 100.0, order_id="e1", fee=5.0),
        _fill(1, "SELL", 10.0, 105.0, order_id="x1", fee=5.0),
        _fill(2, "BUY", 10.0, 100.0, order_id="e2", fee=15.0),
        _fill(3, "SELL", 10.0, 102.0, order_id="x2", fee=15.0),
        _fill(4, "BUY", 10.0, 100.0, order_id="e3", fee=15.0),
        _fill(5, "SELL", 10.0, 99.0, order_id="x3", fee=15.0),
    ]

    trips = round_trips_from_fills(fills)
    stats = compute_statistics(trips)

    assert stats.expectancy == Decimal("-3.33")  # (40 - 10 - 40) / 3
    assert stats.expectancy < 0
    assert stats.win_rate == pytest.approx(1 / 3)
    assert stats.profit_factor == pytest.approx(0.8)
    assert stats.profit_factor < 1.0
    # gross_profit / gross_loss keep their documented gross meanings.
    assert stats.gross_profit == Decimal("70.00")
    assert stats.gross_loss == Decimal("-10.00")


def test_round_trips_from_fills_cost_by_order_no_double_counting_on_partial_fills() -> None:
    fills = [
        _fill(0, "BUY", 4.0, 100.0, order_id="e1", fee=99.0),
        _fill(1, "BUY", 6.0, 100.0, order_id="e1", fee=99.0),
        _fill(5, "SELL", 10.0, 110.0, order_id="x1", fee=99.0),
    ]

    trips = round_trips_from_fills(
        fills,
        cost_by_order={"e1": Decimal("25.00"), "x1": Decimal("15.00")},
    )

    assert len(trips) == 1
    trip = trips[0]
    assert trip.gross_pnl == Decimal("100.00")
    assert trip.costs == Decimal("40.00")
    assert trip.net_pnl == Decimal("60.00")


def test_round_trips_from_fills_cost_by_order_overrides_and_falls_back() -> None:
    fills = [
        _fill(0, "BUY", 10.0, 100.0, order_id="e1", fee=12.0),
        _fill(5, "SELL", 10.0, 105.0, order_id="x1", fee=8.0),
    ]

    # Explicit Decimal("0") in cost_by_order overrides record fee; absent order falls back.
    trips = round_trips_from_fills(fills, cost_by_order={"e1": Decimal("0")})

    assert len(trips) == 1
    assert trips[0].costs == Decimal("8.00")
    assert trips[0].net_pnl == Decimal("42.00")


def test_round_trips_from_fills_scale_in_and_partial_exit_fees() -> None:
    fills = [
        _fill(0, "BUY", 5.0, 100.0, order_id="e1", fee=10.0),
        _fill(1, "BUY", 5.0, 104.0, order_id="e2", fee=10.0),
        _fill(3, "SELL", 4.0, 110.0, order_id="x1", fee=6.0),
        _fill(5, "SELL", 6.0, 110.0, order_id="x2", fee=9.0),
    ]

    trips = round_trips_from_fills(fills)

    assert len(trips) == 1
    trip = trips[0]
    assert trip.gross_pnl == Decimal("80.00")
    assert trip.costs == Decimal("35.00")
    assert trip.net_pnl == Decimal("45.00")


def test_round_trips_from_fills_reversal_splits_fee_without_double_counting() -> None:
    fills = [
        _fill(0, "BUY", 10.0, 100.0, order_id="e1", fee=15.0),
        # Closes 10 long (10/25 * 25 = 10), opens 15 short (15/25 * 25 = 15).
        _fill(5, "SELL", 25.0, 110.0, order_id="r1", fee=25.0),
        _fill(10, "BUY", 15.0, 105.0, order_id="x2", fee=15.0),
    ]

    trips = round_trips_from_fills(fills)

    assert len(trips) == 2
    assert trips[0].side == "LONG"
    assert trips[0].gross_pnl == Decimal("100.00")
    assert trips[0].costs == Decimal("25.00")
    assert trips[0].net_pnl == Decimal("75.00")
    assert trips[1].side == "SHORT"
    assert trips[1].gross_pnl == Decimal("75.00")
    assert trips[1].costs == Decimal("30.00")
    assert trips[1].net_pnl == Decimal("45.00")
    assert sum(t.costs for t in trips) == Decimal("55.00")


def test_round_trips_from_fills_reversal_with_multi_fill_cost_by_order() -> None:
    fills = [
        _fill(0, "BUY", 10.0, 100.0, order_id="e1"),
        # Reversing order r1 fills in two records:
        # qty 15 (closes 10, opens 5) + qty 10 (adds 10 short).
        # Total qty for r1 = 25, total cost = 25
        # -> qty 15 gets 15 (10 closing, 5 opening), qty 10 gets 10.
        _fill(5, "SELL", 15.0, 110.0, order_id="r1"),
        _fill(6, "SELL", 10.0, 110.0, order_id="r1"),
        _fill(10, "BUY", 15.0, 105.0, order_id="x2"),
    ]

    trips = round_trips_from_fills(
        fills,
        cost_by_order={"e1": Decimal("15.00"), "r1": Decimal("25.00"), "x2": Decimal("15.00")},
    )

    assert len(trips) == 2
    assert trips[0].costs == Decimal("25.00")  # 15 (e1) + 10 (r1 closing portion)
    assert trips[1].costs == Decimal("30.00")  # 5 + 10 (r1 opening portions) + 15 (x2)
    assert sum(t.costs for t in trips) == Decimal("55.00")


def test_round_trips_from_fills_ignores_rejected_and_unclosed_fees() -> None:
    fills = [
        _fill(0, "BUY", 10.0, 100.0, order_id="rej", fee=50.0, rejected=True),
        _fill(1, "BUY", 10.0, 100.0, order_id="e1", fee=10.0),
        _fill(2, "SELL", 10.0, 105.0, order_id="x1", fee=10.0),
        _fill(3, "BUY", 10.0, 105.0, order_id="open1", fee=12.0),
    ]

    trips = round_trips_from_fills(fills)

    assert len(trips) == 1
    assert trips[0].costs == Decimal("20.00")
    assert trips[0].net_pnl == Decimal("30.00")


def _candle(minute: int, price: float) -> Candle:
    p = Price(Decimal(str(price)))
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(Decimal("1000")),
        timestamp=_T0 + timedelta(minutes=minute),
    )


class _OneRoundTrip:
    strategy_id = "one-trip"
    version = "1.0.0"

    def __init__(self) -> None:
        self.signals: list[Signal] = []
        self._bars = 0

    def on_start(self, context: Any) -> None:
        return None

    def on_stop(self) -> None:
        return None

    def on_quote(self, context: Any, quote: Any) -> None:
        return None

    def on_depth(self, context: Any, depth: Any) -> None:
        return None

    def on_fill(self, context: Any, fill: Any) -> None:
        return None

    def on_event(self, event: Any) -> None:
        return None

    def on_bar(self, context: Any, bar: Candle) -> None:
        self._bars += 1
        if self._bars == 1:
            self.signals.append(
                Signal(
                    instrument=_INST,
                    direction=OrderSide.BUY,
                    strength=1.0,
                    reason="entry",
                    quantity=Quantity(Decimal("10")),
                    metadata={},
                    timestamp=bar.timestamp,
                )
            )
        elif self._bars == 3:
            self.signals.append(
                Signal(
                    instrument=_INST,
                    direction=OrderSide.SELL,
                    strength=1.0,
                    reason="exit",
                    quantity=Quantity(Decimal("10")),
                    metadata={},
                    timestamp=bar.timestamp,
                )
            )


def test_backtest_result_expectancy_matches_net_equity_change_with_fees() -> None:
    from tradex_replay.backtest import BacktestEngine

    candles = [
        _candle(0, 100.0),
        _candle(1, 100.0),  # BUY fills @ 100
        _candle(2, 102.0),
        _candle(3, 102.0),  # SELL fills @ 102 (gross +20)
        _candle(4, 102.0),
    ]
    res = BacktestEngine().run(_OneRoundTrip(), candles)

    assert res.total_fees > 0
    assert res.gross_metrics == ()
    assert sum(res.cost_by_order.values()) == pytest.approx(res.total_fees, abs=0.01)
    assert all("order_id" in f and "fee" in f for f in res.fills)

    trips = round_trips_from_fills(res.fills)
    assert len(trips) == 1
    gross_expectancy = float(trips[0].gross_pnl)
    net_equity_change = res.equity_curve[-1] - res.equity_curve[0]

    assert float(sum(t.net_pnl for t in trips)) == pytest.approx(net_equity_change, abs=0.05)
    assert res.expectancy == pytest.approx(net_equity_change, abs=0.05)
    assert res.expectancy < gross_expectancy
    assert res.win_rate == (0.0 if net_equity_change <= 0 else 1.0)


def test_pipeline_record_backtest_state_false_does_not_accumulate_cost_by_order() -> None:
    from tradex_application.pipeline import ExecutionKnobs, Guards, ListEventSource, build_pipeline
    from tradex_domain.clocks import SimClock
    from tradex_domain.execution import OrderRequest
    from tradex_domain.plan import PlanSpec
    from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
    from tradex_domain.strategy import StrategySpec
    from tradex_domain.value_objects import Money
    from tradex_execution.fees import FeeCalculator
    from tradex_execution.fill_sources import SimulatedFillSource
    from tradex_execution.recovery import InMemoryEventStore

    limits = RiskLimits(
        max_order_value=UNBOUNDED,
        max_position_value=UNBOUNDED,
        max_orders_per_minute=-1,
        max_daily_loss_amt=UNBOUNDED,
        max_drawdown_pct=UNBOUNDED,
    )
    plan = PlanSpec(
        universe=(str(_INST.instrument_id),),
        screen=None,
        scan=None,
        strategy=StrategySpec(id="noop"),
        risk=limits,
        sizing={},
        fill_model="simulated",
    )
    pipeline = build_pipeline(
        plan=plan,
        source=ListEventSource([]),
        order_events=ListEventSource([]),
        clock=SimClock(start=_T0),
        fill_source=SimulatedFillSource(),
        journal=InMemoryEventStore(),
        limits=limits,
        guards=Guards.memory(),
        on_handler_error="abort",
        opening_cash=Money(amount=Decimal("100000")),
        cash_source=None,
        fees=FeeCalculator(),
        metrics=None,
        bus_threading="plain",
        corporate_actions=None,
        execution=ExecutionKnobs.backtest(),
        allow_short=True,
        record_backtest_state=False,
    )
    try:
        candle = _candle(0, 100.0)
        pipeline.step(candle)
        pipeline.engine.submit(
            OrderRequest(
                instrument=_INST,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=Quantity(value=Decimal("10")),
                price=Price(value=Decimal("100")),
                correlation_id=CorrelationId(value="live-1"),
                reference_timestamp=candle.timestamp,
            )
        )
        assert pipeline.cost_by_order == {}
        assert pipeline.recorded_fills == []
    finally:
        pipeline.close()

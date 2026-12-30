"""The stop/target fill model lives with the simulated fill source (W3A T12)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from tradex_domain import OHLC, Candle, OrderSide, OrderStatus, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import OrderId, Price, Quantity
from tradex_execution.fill_sources import ProtectiveExitModel

INST = Equity.of("NSE", "RELIANCE")
TS = datetime(2026, 9, 1, tzinfo=UTC)


def _p(v: float) -> Price:
    return Price(value=Decimal(str(v)))


def _bar(o: float, h: float, low: float, c: float) -> Candle:
    return Candle(
        instrument=INST, timeframe=Timeframe.D1,
        ohlc=OHLC(open=_p(o), high=_p(h), low=_p(low), close=_p(c)),
        volume=Quantity(value=Decimal("1000")), timestamp=TS,
    )


class _Engine:
    def __init__(self) -> None:
        self.requests: list = []

    def submit(self, request):
        self.requests.append(request)
        return SimpleNamespace(order_id=OrderId(value=f"o{len(self.requests)}"))


def _model(engine: _Engine) -> ProtectiveExitModel:
    cache = SimpleNamespace(
        get_position=lambda inst: SimpleNamespace(quantity=Quantity(value=Decimal("10"))),
        get_order=lambda oid: None,
    )
    return ProtectiveExitModel(
        engine=engine, cache=cache, clock=SimpleNamespace(now=lambda: TS),
        execution_policy="stress", stop_gap_bps=Decimal("25"), partial_fills=False,
    )


def _entry_fill(side=OrderSide.BUY, price=1010.0):
    return SimpleNamespace(
        order_id=OrderId(value="entry"), instrument=INST, side=side, price=_p(price),
        quantity=Quantity(value=Decimal("10")), timestamp=TS, correlation_id=None,
    )


def _d(v: float | None) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def _armed(stop: float, target: float | None, trailing: float | None = None):
    engine = _Engine()
    model = _model(engine)
    # The model's levels are Decimal (b3b36b9d); a float is refused by Price.
    model.register_bracket(_entry_fill(), _d(stop), _d(target), _d(trailing))
    return engine, model


def test_gap_through_stop_fills_at_the_bars_worst_print():
    engine, model = _armed(1000.0, 1100.0)
    model.maybe_exit(_bar(990.0, 995.0, 980.0, 985.0))
    (req,) = engine.requests
    assert req.tag == "backtest-protective-exit"
    assert req.side is OrderSide.SELL and req.quantity.value == Decimal("10")
    assert req.price.value == Decimal("980.0")


def test_target_is_a_limit_and_fills_at_its_level():
    engine, model = _armed(1000.0, 1100.0)
    model.maybe_exit(_bar(1050.0, 1150.0, 1040.0, 1120.0))
    (req,) = engine.requests
    assert req.price.value == Decimal("1100.0")


def test_both_legs_pierced_takes_the_stop_and_flags_the_bar_ambiguous():
    engine, model = _armed(1000.0, 1100.0)
    model.maybe_exit(_bar(1050.0, 1150.0, 990.0, 1000.0))
    (req,) = engine.requests
    assert req.stop_loss_price.value == Decimal("1000.0")
    fill = SimpleNamespace(
        order_id=OrderId(value="o1"), correlation_id=req.correlation_id,
    )
    assert model.exit_field(fill, "kind", None) == "stop"
    assert model.exit_field(fill, "dual_hit", False) is True


def test_untriggered_bar_ratchets_the_trailing_stop_without_exiting():
    engine, model = _armed(1000.0, None, trailing=10.0)
    model.maybe_exit(_bar(1010.0, 1050.0, 1005.0, 1040.0))
    assert engine.requests == []
    # stop is now high-water - jump = 1050 - 10; a dip to 1035 exits.
    model.maybe_exit(_bar(1040.0, 1041.0, 1035.0, 1036.0))
    assert len(engine.requests) == 1


class _RefusingEngine(_Engine):
    def submit(self, request):
        receipt = super().submit(request)
        receipt.status = OrderStatus.REJECTED
        return receipt


def test_a_refused_exit_is_tried_once_per_bar_and_stays_armed():
    engine = _RefusingEngine()
    model = _model(engine)
    model.register_bracket(_entry_fill(), _d(1000.0), _d(1100.0), None)
    bar = _bar(1010.0, 1010.0, 990.0, 995.0)
    model.maybe_exit(bar)
    assert len(engine.requests) == 1
    model.maybe_exit(bar)
    assert len(engine.requests) == 2


def test_a_lone_stop_on_the_wrong_side_is_not_armed(caplog):
    engine, model = _armed(1020.0, None)  # entry 1010, BUY
    assert "not armed" in caplog.text
    model.maybe_exit(_bar(1010.0, 1012.0, 1005.0, 1008.0))
    assert engine.requests == []


def test_an_invalid_pair_against_the_fill_is_logged_and_not_armed(caplog):
    engine, model = _armed(1000.0, 1005.0)  # entry 1010, BUY: target behind the fill
    assert "not armed" in caplog.text
    model.maybe_exit(_bar(1010.0, 1012.0, 990.0, 1008.0))
    assert engine.requests == []

def test_a_clamped_exit_that_fills_releases_its_lot() -> None:
    """Another resting exit owes 4 of 10: this one sells 6, the other 4 stay armed."""
    resting = {
        "other": SimpleNamespace(
            tag=ProtectiveExitModel.EXIT_TAG, side=OrderSide.SELL, instrument=INST,
            strategy_id="other", quantity=Quantity(value=Decimal("4")),
            filled_quantity=Quantity(value=Decimal("0")),
        )
    }
    engine = _Engine()
    model = _model(engine)
    model._cache.get_order = resting.get
    model._resting_orders["other"] = {}
    submit = engine.submit

    def submit_and_fill(request):
        receipt = submit(request)
        model.on_fill(SimpleNamespace(
            order_id=receipt.order_id, instrument=INST, side=request.side,
            price=request.price, quantity=request.quantity, timestamp=TS,
            correlation_id=request.correlation_id, strategy_id=None,
        ), prune_flat_cache=False)
        return receipt

    engine.submit = submit_and_fill
    model.register_bracket(_entry_fill(), _d(1000.0), _d(1100.0), None)

    model.maybe_exit(_bar(999.0, 999.0, 990.0, 995.0))
    del model._resting_orders["other"]
    model.maybe_exit(_bar(999.0, 999.0, 990.0, 995.0))

    assert [r.quantity.value for r in engine.requests] == [Decimal("6"), Decimal("4")]

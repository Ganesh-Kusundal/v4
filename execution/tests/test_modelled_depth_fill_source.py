"""W3G — modelled-depth fills: spread from the bar, never better than the bar.

Three properties, each one a way a simulated fill could be quietly optimistic:

 1. **Never better than the bar range.** A buy fills at or above the bar's low,
    a sell at or below its high. A fill better than anything the bar traded at
    is a discount, and it is the optimism that makes a backtest look profitable.
 2. **The label travels.** Every fill carries the model that produced it, so a
    report cannot show a modelled number and call it a fill the venue gave.
 3. **A tighter spread never worsens PnL.** Monotone in the spread: if the
    model is a cost, charging less of it cannot turn a winner into a loser.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from tradex_domain.enums import OrderSide, OrderType, Timeframe
from tradex_domain.execution import OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.fill_sources import (
    BrokerFillSource,
    ModelledDepthFillSource,
    PaperFillSource,
    SimulatedFillSource,
)

_INST = Equity.of("NSE", "RELIANCE")
_TS = datetime(2026, 8, 5, 9, 20, tzinfo=UTC)


def _bar(low: str = "99", high: str = "101", close: str = "100") -> Candle:
    return Candle(
        instrument=_INST,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(Decimal(close)),
            high=Price(Decimal(high)),
            low=Price(Decimal(low)),
            close=Price(Decimal(close)),
        ),
        volume=Quantity(Decimal("10000")),
        timestamp=_TS,
    )


def _source(*, bar: Candle | None = None, spread: str = "0.1", **kwargs) -> ModelledDepthFillSource:
    return ModelledDepthFillSource(
        bar_provider=lambda instrument, ts: bar,
        spread_fraction_of_range=Decimal(spread),
        **kwargs,
    )


def _request(
    *, side: OrderSide = OrderSide.BUY, price: str | None = "100",
    order_type: OrderType = OrderType.MARKET, qty: str = "10",
) -> OrderRequest:
    return OrderRequest(
        instrument=_INST,
        side=side,
        order_type=order_type,
        quantity=Quantity(Decimal(qty)),
        price=None if price is None else Price(Decimal(price)),
        reference_timestamp=_TS,
    )


# -- T1: never better than the bar range ------------------------------------


@pytest.mark.parametrize("side", [OrderSide.BUY, OrderSide.SELL])
def test_fill_never_better_than_bar_range(side: OrderSide) -> None:
    bar = _bar()
    _order, fill = _source(bar=bar).submit(_request(side=side, price=None))

    assert fill is not None
    if side == OrderSide.BUY:
        assert fill.price.value >= bar.ohlc.low.value
    else:
        assert fill.price.value <= bar.ohlc.high.value


def test_a_buy_pays_the_half_spread_above_the_bar_close() -> None:
    # range 2.00, fraction 0.1 -> total spread 0.20 -> half 0.10.
    _order, fill = _source(bar=_bar()).submit(_request(price=None))
    assert fill is not None
    assert fill.price.value == Decimal("100.10")


def test_a_sell_receives_the_half_spread_below_the_bar_close() -> None:
    _order, fill = _source(bar=_bar()).submit(
        _request(side=OrderSide.SELL, price=None)
    )
    assert fill is not None
    assert fill.price.value == Decimal("99.90")


def test_a_limit_the_bar_never_reached_does_not_fill() -> None:
    """A buy limit under the bar's low is not a fill at a bargain price."""
    bar = _bar()
    source = _source(bar=bar)
    order, fill = source.submit(
        _request(order_type=OrderType.LIMIT, price="98")
    )

    assert fill is None
    assert order.status.value == "ACK"


def test_a_reachable_limit_still_caps_the_price() -> None:
    bar = _bar()
    _order, fill = _source(bar=bar).submit(
        _request(order_type=OrderType.LIMIT, price="100.05")
    )

    assert fill is not None
    assert fill.price.value <= Decimal("100.05")


def test_no_bar_means_no_spread_but_still_a_labelled_fill() -> None:
    _order, fill = _source(bar=None).submit(_request())
    assert fill is not None
    assert fill.price.value == Decimal("100")
    assert fill.fill_model == "modelled_depth"


def test_the_participation_cap_is_the_shared_one() -> None:
    source = _source(
        bar=_bar(), max_fill_fraction=Decimal("0.1"),
        volume_provider=lambda instrument, ts: Decimal("50"),
    )
    _order, fill = source.submit(_request(qty="100"))
    assert fill is not None
    assert fill.quantity.value == Decimal("5")


def test_the_existing_slippage_family_still_applies() -> None:
    from tradex_execution.slippage import FixedSlippageModel

    source = _source(bar=_bar(), slippage_model=FixedSlippageModel(Decimal("0.05")))
    _order, fill = source.submit(_request(price=None))
    assert fill is not None
    assert fill.price.value == Decimal("100.15")


# -- T2: the result is labelled with the model that produced it --------------


@pytest.mark.parametrize(
    ("source", "label"),
    [
        (SimulatedFillSource(), "simulated"),
        (PaperFillSource(), "paper"),
        (_source(bar=_bar()), "modelled_depth"),
    ],
)
def test_result_labels_fill_model(source, label: str) -> None:
    _order, fill = source.submit(_request())
    assert fill is not None
    assert fill.fill_model == label


def test_a_broker_source_declares_its_label() -> None:
    assert BrokerFillSource.fill_model_name == "broker"


def test_an_unlabelled_source_leaves_the_field_empty() -> None:
    """``None`` means "did not say", never a guessed name."""

    class _Anon(SimulatedFillSource):
        fill_model_name = None

    _order, fill = _Anon().submit(_request())
    assert fill is not None
    assert fill.fill_model is None


# -- T3: a tighter spread never worsens PnL --------------------------------


@pytest.mark.parametrize("side", [OrderSide.BUY, OrderSide.SELL])
@given(
    tight=st.decimals(min_value="0", max_value="0.05", places=4),
    wide=st.decimals(min_value="0.1", max_value="0.5", places=4),
    exit_=st.decimals(min_value="90", max_value="110", places=2),
)
@settings(max_examples=50, deadline=None)
def test_a_tighter_spread_never_worsens_pnl(
    side: OrderSide, tight: Decimal, wide: Decimal, exit_: Decimal
) -> None:
    bar = _bar()
    priced = {}
    for name, spread in (("tight", tight), ("wide", wide)):
        _order, fill = _source(bar=bar, spread=str(spread)).submit(
            _request(side=side, price=None)
        )
        assert fill is not None
        priced[name] = fill.price.value * Decimal("10")

    qty = Decimal("10")
    exit_price = Price(exit_)
    if side == OrderSide.BUY:
        pnl_tight = (exit_price.value - priced["tight"] / qty) * qty
        pnl_wide = (exit_price.value - priced["wide"] / qty) * qty
        # A cheaper entry is never a worse outcome.
        assert priced["tight"] <= priced["wide"]
        assert pnl_tight >= pnl_wide
    else:
        pnl_tight = (priced["tight"] / qty - exit_price.value) * qty
        pnl_wide = (priced["wide"] / qty - exit_price.value) * qty
        # A richer exit is never a worse outcome.
        assert priced["tight"] >= priced["wide"]
        assert pnl_tight >= pnl_wide

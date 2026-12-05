"""Whole-lot risk sizing and the lone-stop rule (Task 7).

Mirrors the round-number fixtures in
``trading/tests/strategy/test_position_sizing.py``: entry 2500, stop 2475
(25.00 away = 500 ticks at a 0.05 tick), lot 50, so the risk per lot is
``500 x 0.05 x 50 = 1250``.

Two defects these tests pin:

* (a) ``_from_risk`` floored ``lots * lot`` to whole **shares**, so a
  9,999-rupee risk budget at 1,250 per lot produced 399 units — 7.98 lots,
  which a venue rejects. The whole-lot answer is 7 lots = 350 units. The
  ``_cap`` branch had the same shape (its ``cap / lot * lot`` was a no-op),
  so a cap of 999,999 must land on 350, not 399.
* (b) The sizer read a **lone** ``stop_loss_price`` for its risk distance,
  but ``protective_request`` drops a lone leg (the venue carries stops only
  as a pair). A lone stop therefore sized the trade against protection the
  order does not carry. It must take the no-stop (fallback) path, and the
  resulting request must carry no legs.
"""

from __future__ import annotations

from decimal import Decimal

from tradex_domain import OrderSide, Signal
from tradex_domain.enums import ExchangeId
from tradex_domain.instruments import Equity, InstrumentId, InstrumentMeta
from tradex_domain.value_objects import Price, Quantity
from tradex_strategy.core.brackets import protective_request
from tradex_strategy.core.sizing import PositionSizer

ENTRY = Decimal("2500")
STOP = Decimal("2475")
TARGET = Decimal("2550")
LOT = Decimal("50")
BIG_CAP = Decimal("5000000")


def _instrument() -> Equity:
    return Equity(
        instrument_id=InstrumentId.equity("NSE", "RELIANCE"),
        symbol="RELIANCE",
        exchange=ExchangeId.NSE,
        lot_size=LOT,
        tick_size=Decimal("0.05"),
        meta=InstrumentMeta(),
    )


def _signal(
    *,
    stop: Decimal | None = STOP,
    target: Decimal | None = TARGET,
    side: OrderSide = OrderSide.BUY,
) -> Signal:
    metadata: dict[str, object] = {}
    if stop is not None:
        metadata["stop_loss_price"] = stop
    if target is not None:
        metadata["target_price"] = target
    return Signal(
        instrument=_instrument(),
        direction=side,
        strength=1.0,
        reason="task7",
        quantity=None,
        metadata=metadata,
    )


def _sizer(**overrides: object) -> PositionSizer:
    kwargs: dict[str, object] = {
        "max_order_value": BIG_CAP,
        "risk_fraction": Decimal("0.01"),
        "equity": Decimal("1000000"),
    }
    kwargs.update(overrides)
    return PositionSizer(**kwargs)  # type: ignore[arg-type]


def test_risk_sizing_floors_to_whole_lots_not_whole_shares() -> None:
    # Budget 9,999 = 1% of 999,900; at 1,250 risk per lot that is 7.9992 lots.
    # Whole lots: 7 lots = 350 units. Whole shares (the bug): 399 units.
    decision = _sizer(equity=Decimal("999900")).size(_signal(), reference_price=ENTRY)

    assert decision.ok
    assert decision.source == "stop_distance"
    assert decision.quantity is not None
    assert decision.quantity.value % LOT == 0
    assert decision.quantity == Quantity(Decimal("350"))
    assert decision.quantity.value <= Decimal("399")
    assert decision.lots == Decimal("7")


def test_the_notional_cap_also_lands_on_a_whole_lot() -> None:
    # The risk formula alone would give 8 lots = 400 units, but the cap is
    # 999,999 / 2,500 = 399.96 units. _cap must floor that to a whole lot
    # (350), not pass 399 through — 399 is not a tradeable quantity at lot 50.
    decision = _sizer(max_order_value=Decimal("999999")).size(
        _signal(), reference_price=ENTRY
    )

    assert decision.ok
    assert decision.clamped_by == "max_order_value"
    assert decision.quantity is not None
    assert decision.quantity.value % LOT == 0
    assert decision.quantity == Quantity(Decimal("350"))


def test_a_lone_stop_sizes_by_the_no_stop_path_and_carries_no_leg() -> None:
    sizer = _sizer(fallback_notional=Decimal("500000"))
    lone = sizer.size(_signal(target=None), reference_price=ENTRY)
    no_stop = sizer.size(_signal(stop=None, target=None), reference_price=ENTRY)

    # The lone stop is not protection the venue will carry, so it must not
    # size the trade: identical size, by the fallback, as a signal with no
    # stop at all (500,000 / 2,500 = 200 units, a whole 4 lots).
    assert lone.source == no_stop.source == "fallback_notional"
    assert lone.quantity == no_stop.quantity == Quantity(Decimal("200"))

    request = protective_request(
        signal=_signal(target=None),
        entry=Price(value=ENTRY),
        quantity=lone.quantity,  # type: ignore[arg-type]
    )
    assert getattr(request, "stop_loss_price", None) is None
    assert getattr(request, "target_price", None) is None


def test_an_invalid_pair_sizes_by_the_no_stop_path() -> None:
    # Target below entry on a BUY does not bracket it, so
    # ``protective_request`` drops the pair; the sizer must not use the stop.
    sizer = _sizer(fallback_notional=Decimal("500000"))
    decision = sizer.size(
        _signal(target=Decimal("2400")), reference_price=ENTRY
    )

    assert decision.source == "fallback_notional"
    assert decision.quantity == Quantity(Decimal("200"))


def test_a_valid_pair_keeps_stop_distance_sizing() -> None:
    # Regression guard: 1% of 1,000,000 = 10,000 at 1,250 per lot = 8 lots.
    decision = _sizer().size(_signal(), reference_price=ENTRY)

    assert decision.ok
    assert decision.source == "stop_distance"
    assert decision.quantity == Quantity(Decimal("400"))
    assert decision.lots == Decimal("8")
    assert decision.risk_per_lot == Decimal("1250")
    assert decision.clamped_by is None

    request = protective_request(
        signal=_signal(),
        entry=Price(value=ENTRY),
        quantity=decision.quantity,  # type: ignore[arg-type]
    )
    assert request.stop_loss_price == Price(value=STOP)
    assert request.target_price == Price(value=TARGET)

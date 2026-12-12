"""W6A T3 — a derivative bar at ``ts`` never sees its underlying's later bar.

Causality here is not a convention the strategy is asked to respect; ``at()``
enforces it, and these tests are the ones that would fail if the clock were
read from "the latest bar" instead of "the last bar at or before ``ts``".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from tradex_domain.enums import ExchangeId, Timeframe
from tradex_domain.market import OHLC, Candle, Quote
from tradex_domain.value_objects import InstrumentId, Price, Quantity
from tradex_strategy.core.views import MarketView

_T0 = datetime(2026, 6, 1, 9, 15)


def _candle(prefix: str, minute: int, close: float) -> Candle:
    stamp = _T0 + timedelta(minutes=minute)
    price = Decimal(str(close))
    return Candle(
        instrument=InstrumentId.equity(ExchangeId.NSE.value, prefix),
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=price),
            high=Price(value=price),
            low=Price(value=price),
            close=Price(value=price),
        ),
        volume=Quantity(value=Decimal("100")),
        timestamp=stamp,
    )


def _view() -> MarketView:
    underlying = InstrumentId.equity(ExchangeId.NSE.value, "NIFTY")
    option = InstrumentId.option(
        ExchangeId.NSE.value, "NIFTY", _T0.date(), Decimal("25000"), "CE"
    )
    bars = {
        underlying: [_candle("NIFTY", 0, 100), _candle("NIFTY", 1, 101)],
        option: [_candle("NIFTY", 0, 50), _candle("NIFTY", 1, 51)],
    }
    return MarketView({}, bars=bars)


def test_a_later_bar_is_never_visible() -> None:
    view = _view()
    state = view.at(_T0)

    assert state[InstrumentId.equity(ExchangeId.NSE.value, "NIFTY")].ohlc.close.value == (
        Decimal("100")
    )


def test_a_bar_stamped_exactly_at_ts_counts_as_seen() -> None:
    view = _view()
    underlying = InstrumentId.equity(ExchangeId.NSE.value, "NIFTY")

    assert view.bar_at(underlying, _T0 + timedelta(minutes=1)).ohlc.close.value == Decimal("101")


def test_a_time_before_the_first_bar_has_no_state() -> None:
    view = _view()

    underlying = InstrumentId.equity(ExchangeId.NSE.value, "NIFTY")

    assert view.at(_T0 - timedelta(minutes=1)) == {}
    assert view.bar_at(underlying, _T0 - timedelta(days=1)) is None


def test_every_linked_instrument_answers_at_the_same_instant() -> None:
    view = _view()
    option = InstrumentId.option(
        ExchangeId.NSE.value, "NIFTY", _T0.date(), Decimal("25000"), "CE"
    )

    state = view.at(_T0 + timedelta(minutes=1))

    assert len(state) == 2
    assert state[option].ohlc.close.value == Decimal("51")


def test_the_order_is_stable() -> None:
    view = _view()
    first = [str(key) for key in view.at(_T0)]
    second = [str(key) for key in view.at(_T0)]

    assert first == second == sorted(first)


def test_an_unknown_instrument_is_absent_not_none() -> None:
    view = _view()
    stranger = InstrumentId.equity(ExchangeId.NSE.value, "RELIANCE")

    assert stranger not in view.at(_T0)
    assert view.bar_at(stranger, _T0) is None


def test_quotes_still_work_without_bars() -> None:
    quote = Quote(
        instrument=InstrumentId.equity(ExchangeId.NSE.value, "NIFTY"),
        ltp=Price(value=Decimal("100")),
    )
    view = MarketView({quote.instrument: quote})

    assert view.ltp(quote.instrument).value == Decimal("100")
    assert view.at(_T0) == {}


def test_a_naive_query_against_aware_bars_raises() -> None:
    aware = Candle(
        instrument=InstrumentId.equity(ExchangeId.NSE.value, "NIFTY"),
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=Decimal("1")),
            high=Price(value=Decimal("1")),
            low=Price(value=Decimal("1")),
            close=Price(value=Decimal("1")),
        ),
        volume=Quantity(value=Decimal("1")),
        timestamp=datetime(2026, 6, 1, 9, 15, tzinfo=UTC),
    )
    view = MarketView({}, bars={aware.instrument: [aware]})

    with pytest.raises(ValueError, match="different timescale"):
        view.at(_T0)


def test_the_bars_are_snapshotted_not_live() -> None:
    """A bar appended after construction does not change an existing view."""
    series = [_candle("NIFTY", 0, 100)]
    view = MarketView({}, bars={InstrumentId.equity(ExchangeId.NSE.value, "NIFTY"): series})
    series.append(_candle("NIFTY", 1, 999))

    assert view.at(_T0 + timedelta(minutes=1))[
        InstrumentId.equity(ExchangeId.NSE.value, "NIFTY")
    ].ohlc.close.value == Decimal("100")

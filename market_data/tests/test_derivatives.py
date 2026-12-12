"""W6A T2 — derivative bars live in the lake as their own contracts.

What these tests pin: a future and an option are filed under their full
instrument key (never under the underlying's symbol), an expired contract is
stored exactly like a live one, and a non-derivative is refused rather than
filed under a guess.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from tradex_domain.enums import ExchangeId, Timeframe
from tradex_domain.market import OHLC, Candle
from tradex_domain.value_objects import InstrumentId, Price, Quantity
from tradex_market_data.derivatives import (
    contract_kind,
    contract_symbol,
    derivative_frame,
    read_derivatives,
    write_derivatives,
)
from tradex_market_data.lake_writer import LakeWriter

_T0 = datetime(2026, 6, 1, 9, 15)
_EXPIRED = date(2026, 5, 28)


def _candle(instrument_id: InstrumentId, minute: int, close: float) -> Candle:
    price = Decimal(str(close))
    return Candle(
        instrument=instrument_id,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=price),
            high=Price(value=price),
            low=Price(value=price),
            close=Price(value=price),
        ),
        volume=Quantity(value=Decimal("25")),
        timestamp=_T0 + timedelta(minutes=minute),
    )


def _future(expiry: date = date(2026, 6, 25)) -> InstrumentId:
    return InstrumentId.future(ExchangeId.NFO.value, "NIFTY", expiry)


def _option(strike: str = "25000") -> InstrumentId:
    return InstrumentId.option(
        ExchangeId.NFO.value, "NIFTY", date(2026, 6, 4), Decimal(strike), "CE"
    )


def test_a_future_and_an_option_are_different_kinds() -> None:
    assert contract_kind(_future()) == "future"
    assert contract_kind(_option()) == "option"


def test_the_symbol_is_the_contract_not_the_underlying() -> None:
    future = contract_symbol(_future())
    option = contract_symbol(_option())

    assert future != option
    assert future.startswith("NFO:NIFTY:")
    assert "25000" in option


def test_an_equity_is_refused() -> None:
    equity = InstrumentId.equity(ExchangeId.NSE.value, "RELIANCE")

    with pytest.raises(ValueError, match="not a derivative"):
        contract_kind(equity)
    with pytest.raises(ValueError, match="not a derivative"):
        contract_symbol(equity)


def test_a_candle_of_another_timeframe_is_refused() -> None:
    candle = Candle(
        instrument=_future(),
        timeframe=Timeframe.M5,
        ohlc=OHLC(
            open=Price(value=Decimal("1")),
            high=Price(value=Decimal("1")),
            low=Price(value=Decimal("1")),
            close=Price(value=Decimal("1")),
        ),
        volume=Quantity(value=Decimal("1")),
        timestamp=_T0,
    )

    with pytest.raises(ValueError, match="candle is 5m, not 1m"):
        derivative_frame(_future(), [candle])


def test_the_frame_carries_the_contract_and_the_kind() -> None:
    frame = derivative_frame(_future(), [_candle(_future(), 0, 100)])

    assert list(frame.columns) == [
        "symbol", "exchange", "kind", "timeframe", "timestamp",
        "open", "high", "low", "close", "volume",
    ]
    row = frame.iloc[0]
    assert row["symbol"] == contract_symbol(_future())
    assert row["kind"] == "future"
    assert row["exchange"] == "NFO"


def test_an_expired_contract_is_written_and_read_back(tmp_path: Path) -> None:
    """Expiry in the past is the normal case: a chain outlives its contracts."""
    expired = _future(_EXPIRED)
    writer = LakeWriter(tmp_path)

    written = write_derivatives(writer, expired, [_candle(expired, 0, 88)])

    assert written == 1
    frame = read_derivatives(writer.store, expired)
    assert len(frame) == 1
    assert float(frame.iloc[0]["close"]) == 88.0


def test_two_contracts_on_one_underlying_do_not_mix(tmp_path: Path) -> None:
    writer = LakeWriter(tmp_path)
    first, second = _option("25000"), _option("26000")

    write_derivatives(writer, first, [_candle(first, 0, 50)])
    write_derivatives(writer, second, [_candle(second, 0, 10)])

    assert float(read_derivatives(writer.store, first).iloc[0]["close"]) == 50.0
    assert float(read_derivatives(writer.store, second).iloc[0]["close"]) == 10.0

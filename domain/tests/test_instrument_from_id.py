"""W2A T8: ``instrument_from_id`` lives in domain."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from tradex_domain import Equity, Future, Index, Option, instrument_from_id
from tradex_domain.value_objects import InstrumentId


def test_builds_each_instrument_kind_from_its_id() -> None:
    expiry = date(2026, 12, 31)
    for inst in (
        Equity.of("NSE", "RELIANCE"),
        Index.of("IDX", "NIFTY"),
        Future.of("NFO", "NIFTY", expiry),
        Option.of("NFO", "NIFTY", expiry, Decimal("24000"), "CE"),
    ):
        assert instrument_from_id(inst.instrument_id) == inst


def test_option_id_without_strike_is_refused() -> None:
    iid = InstrumentId(exchange="NFO", underlying="NIFTY", expiry=date(2026, 12, 31), right="CE")
    with pytest.raises(ValueError, match="no strike"):
        instrument_from_id(iid)

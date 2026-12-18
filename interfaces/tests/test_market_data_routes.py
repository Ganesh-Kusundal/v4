"""Regression tests for the market-data routes that were broken at HEAD."""

from __future__ import annotations

import asyncio
from decimal import Decimal

from tradex_domain.instruments import Equity
from tradex_domain.market import Quote
from tradex_domain.value_objects import Price, Quantity
from tradex_interfaces.routes import market_data


class _Broker:
    def get_quote(self, instrument):
        return Quote(
            instrument=instrument,
            ltp=Price(Decimal("100.5")),
            bid=Price(Decimal("99.95")),
            ask=Price(Decimal("100.05")),
            volume=Quantity(Decimal("123456")),
        )

    def search(self, query):
        return [Equity.of("NSE", "RELIANCE")]


class _Session:
    broker = _Broker()




def test_search_handler_returns_metadata_dicts():
    from tradex_interfaces.contracts import SearchResultItem

    result = asyncio.run(market_data.search_instruments("REL", _Session()))
    assert result == [
        SearchResultItem(
            instrument_id="NSE:RELIANCE",
            symbol="RELIANCE",
            exchange="NSE",
            asset_class="equity",
        )
    ]


def test_stream_module_imports():
    import tradex_interfaces.routes.stream as stream

    assert callable(stream.ws_stream)

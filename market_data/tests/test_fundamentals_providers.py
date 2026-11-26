from __future__ import annotations

import json

from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.providers.yahoo import (
    YahooFundamentalsProvider,
    to_yahoo_symbol,
)


def _iid(symbol="RELIANCE", exchange="NSE") -> InstrumentId:
    return InstrumentId.equity(exchange, symbol)


def test_symbol_mapping_nse_and_bse():
    assert to_yahoo_symbol(_iid("RELIANCE", "NSE")) == "RELIANCE.NS"
    assert to_yahoo_symbol(_iid("INFY", "BSE")) == "INFY.BO"


def test_symbol_mapping_rejects_index_and_option():
    assert to_yahoo_symbol(InstrumentId.index("IDX", "NIFTY")) is None
    assert (
        to_yahoo_symbol(
            InstrumentId.option(
                "NFO", "NIFTY", __import__("datetime").date(2026, 12, 1), 25000, "CE"
            )
        )
        is None
    )


def _transport(payload: dict):
    return lambda url, headers: json.dumps(payload).encode()


def test_fetch_maps_float_sector_industry_and_leaves_shares_null():
    body = {
        "quoteSummary": {
            "result": [
                {
                    "defaultKeyStatistics": {
                        "floatShares": {"raw": 6_637_879_195},
                        "sharesOutstanding": None,
                    },
                    "summaryProfile": {
                        "sector": "Energy",
                        "industry": "Oil & Gas Refining & Marketing",
                    },
                }
            ]
        }
    }
    provider = YahooFundamentalsProvider(transport=_transport(body))
    snaps = provider.fetch([_iid()])
    assert len(snaps) == 1
    s = snaps[0]
    assert s.float_shares == 6_637_879_195
    assert s.sector == "Energy"
    assert s.industry == "Oil & Gas Refining & Marketing"
    assert s.shares_outstanding is None
    assert s.source == "yahoo"


def test_fetch_skips_unsupported_ids():
    provider = YahooFundamentalsProvider(transport=_transport({"quoteSummary": {"result": [{}]}}))
    assert provider.fetch([InstrumentId.index("IDX", "NIFTY")]) == []


def test_fetch_swallows_bad_json():
    def boom(url, headers):
        raise ValueError("bad")

    assert YahooFundamentalsProvider(transport=boom).fetch([_iid()]) == []

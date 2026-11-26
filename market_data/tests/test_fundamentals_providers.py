from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from datetime import date
from io import BytesIO

import pytest
from tradex_domain.fundamentals import FundamentalsProvider
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.providers.yahoo import (
    YahooFundamentalsProvider,
    to_yahoo_symbol,
)


def _iid(symbol="RELIANCE", exchange="NSE") -> InstrumentId:
    return InstrumentId.equity(exchange, symbol)


def _transport(payload: dict):
    return lambda url, headers: json.dumps(payload).encode()


def _quote(body: bytes):
    """Transport that branches on the URL, as the brief's Step 5 note sanctions.

    The two crumb-handshake calls get a fixed crumb and only the quoteSummary call
    gets the payload under test, so every degrade-to-miss assertion below exercises
    the parse path rather than the wiring.
    """

    def transport(url: str, headers: dict[str, str]) -> bytes:
        return body if "quoteSummary" in url else b"test-crumb"

    return transport


def _summary(default_key_statistics=None, summary_profile=None) -> bytes:
    node: dict = {}
    if default_key_statistics is not None:
        node["defaultKeyStatistics"] = default_key_statistics
    if summary_profile is not None:
        node["summaryProfile"] = summary_profile
    return json.dumps({"quoteSummary": {"result": [node]}}).encode()


def test_symbol_mapping_nse_and_bse():
    assert to_yahoo_symbol(_iid("RELIANCE", "NSE")) == "RELIANCE.NS"
    assert to_yahoo_symbol(_iid("INFY", "BSE")) == "INFY.BO"


def test_symbol_mapping_rejects_index_and_option():
    assert to_yahoo_symbol(InstrumentId.index("IDX", "NIFTY")) is None
    assert (
        to_yahoo_symbol(InstrumentId.option("NFO", "NIFTY", date(2026, 12, 1), 25000, "CE")) is None
    )


def test_fetch_maps_float_sector_industry_and_leaves_shares_null():
    body = {
        "quoteSummary": {
            "result": [
                {
                    "defaultKeyStatistics": {
                        "floatShares": {"raw": 6_637_879_195},
                        # Yahoo does answer this for some symbols. The provider
                        # denies the capability, so it must never be read at all.
                        "sharesOutstanding": {"raw": 7_000_000_000},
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
    def never(url: str, headers: dict[str, str]) -> bytes:
        raise AssertionError("unsupported ids must never reach the transport")

    assert (
        YahooFundamentalsProvider(transport=never).fetch([InstrumentId.index("IDX", "NIFTY")]) == []
    )


def test_fetch_swallows_bad_json():
    def boom(url, headers):
        raise ValueError("bad")

    assert YahooFundamentalsProvider(transport=boom).fetch([_iid()]) == []


def test_provider_declares_and_satisfies_the_contract():
    provider = YahooFundamentalsProvider(transport=_quote(b"{}"))
    assert provider.supports("float_shares")
    assert not provider.supports("isin")
    # isinstance, not issubclass: the Protocol carries the non-method ``name`` member.
    assert isinstance(provider, FundamentalsProvider)


def test_default_transport_is_bound_to_a_cookie_aware_opener():
    provider = YahooFundamentalsProvider()
    # ``urlopen`` installs no HTTPCookieProcessor, so a stateless transport can
    # never carry the A3 cookie the crumb endpoint requires.
    assert provider._transport.__self__ is provider
    assert any(isinstance(h, urllib.request.HTTPCookieProcessor) for h in provider._opener.handlers)


def test_default_transport_keeps_error_bodies_and_refuses_non_https(monkeypatch):
    provider = YahooFundamentalsProvider()

    def fake_open(req, *args, **kwargs):
        raise urllib.error.HTTPError(
            "https://fc.yahoo.com", 404, "Not Found", {}, BytesIO(b"cookie-seed-body")
        )

    monkeypatch.setattr(provider._opener, "open", fake_open)
    # A 404 on the seed still carries Set-Cookie and a crumb call can fail with a
    # body worth logging; an HTTPError is data, not an abort.
    assert provider._transport("https://fc.yahoo.com", {}) == b"cookie-seed-body"

    def no_network(*args, **kwargs):
        raise AssertionError("a non-https url must never be fetched")

    monkeypatch.setattr(provider._opener, "open", no_network)
    with pytest.raises(ValueError):
        provider._transport("http://fc.yahoo.com", {})


def test_empty_crumb_is_not_cached_and_is_warned_about_once(caplog):
    empty = b'{"quoteSummary": {"result": [{}]}}'

    def transport(url: str, headers: dict[str, str]) -> bytes:
        return empty if "quoteSummary" in url else b""  # handshake yields nothing

    provider = YahooFundamentalsProvider(transport=transport)
    with caplog.at_level(logging.WARNING):
        assert provider.fetch([_iid(), _iid("INFY", "BSE")]) == []
    # A broken handshake must be distinguishable from a per-symbol miss, but say
    # it once per instance, and never remember an empty crumb.
    assert provider._crumb is None
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1


def test_fetch_skips_empty_snapshot_payload():
    provider = YahooFundamentalsProvider(transport=_quote(b'{"quoteSummary": {"result": [{}]}}'))
    assert provider.fetch([_iid()]) == []


def test_fetch_skips_unparseable_quote_summary():
    provider = YahooFundamentalsProvider(transport=_quote(b"not json"))
    assert provider.fetch([_iid()]) == []


def test_fetch_skips_bool_float_shares():
    provider = YahooFundamentalsProvider(transport=_quote(_summary({"floatShares": {"raw": True}})))
    assert provider.fetch([_iid()]) == []


@pytest.mark.parametrize("raw", [float("nan"), float("inf")])
def test_fetch_skips_non_finite_float_shares(raw):
    provider = YahooFundamentalsProvider(transport=_quote(_summary({"floatShares": {"raw": raw}})))
    assert provider.fetch([_iid()]) == []


def test_fetch_keeps_an_oversized_integer_share_count():
    # Proves the finiteness guard is float-scoped: math.isfinite() itself overflows
    # on an int this large, and a real (if absurd) count must not become a miss.
    body = _summary({"floatShares": {"raw": 10**400}})
    snaps = YahooFundamentalsProvider(transport=_quote(body)).fetch([_iid()])
    assert [s.float_shares for s in snaps] == [10**400]


@pytest.mark.parametrize(
    "body",
    [
        b"null",
        b"[]",
        b'{"quoteSummary": {"result": ["oops"]}}',
        b'{"quoteSummary": {"result": [{"defaultKeyStatistics": "oops"}]}}',
        b'{"quoteSummary": {"result": [{"summaryProfile": 7}]}}',
    ],
)
def test_fetch_degrades_to_miss_on_malformed_bodies(body):
    provider = YahooFundamentalsProvider(transport=_quote(body))
    assert provider.fetch([_iid()]) == []


def test_fetch_strips_text_fields():
    provider = YahooFundamentalsProvider(
        transport=_quote(_summary(summary_profile={"sector": "  ", "industry": " Refining "}))
    )
    snaps = provider.fetch([_iid()])
    assert len(snaps) == 1
    assert snaps[0].sector is None
    assert snaps[0].industry == "Refining"

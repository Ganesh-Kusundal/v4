from __future__ import annotations

import http.client
import json
import logging
import urllib.error
import urllib.request
from datetime import date
from datetime import date as _date
from decimal import Decimal
from decimal import Decimal as _Decimal
from io import BytesIO

import pytest
from tradex_domain.fundamentals import FundamentalsProvider, FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.providers import (
    build_providers,
    coalesce,
    is_absent,
    merge_snapshots,
)
from tradex_market_data.fundamentals.providers.nse import NSEFundamentalsProvider
from tradex_market_data.fundamentals.providers.yahoo import (
    YahooFundamentalsProvider,
    to_yahoo_symbol,
)


def _iid(symbol="RELIANCE", exchange="NSE") -> InstrumentId:
    return InstrumentId.equity(exchange, symbol)


# Both providers send the same anti-bot UA; asserting the literal rather than
# importing the private constant keeps the header tests mutation-proof (delete
# the header and production is silently dead while the suite stays green).
_UA = "Mozilla/5.0 (compatible; TradeXFundamentals/1.0)"


def _sent_headers(req: urllib.request.Request) -> dict[str, str]:
    """Headers as they leave the default transport, names lower-cased.

    ``urllib.request.Request`` capitalizes header names on construction
    (``User-Agent`` -> ``User-agent``), so comparisons go case-insensitive.
    """
    return {name.lower(): value for name, value in req.header_items()}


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


def test_https_guard_message_carries_no_query_or_crumb(monkeypatch):
    """F7: the guard fires on *built* quoteSummary urls, which carry the crumb.

    Provider failures are logged with the exception text, so echoing the full url
    put a live session crumb into every log line that fired. The message keeps the
    scheme://host/path and drops query and fragment entirely.
    """
    provider = YahooFundamentalsProvider()

    def no_network(*args, **kwargs):
        raise AssertionError("a non-https url must never be fetched")

    monkeypatch.setattr(provider._opener, "open", no_network)
    url = (
        "http://query1.finance.yahoo.com/v10/finance/quoteSummary/RELIANCE.NS"
        "?modules=defaultKeyStatistics,summaryProfile&crumb=SECRET-CRUMB"
    )
    with pytest.raises(ValueError) as excinfo:
        provider._transport(url, {})
    message = str(excinfo.value)
    assert "SECRET-CRUMB" not in message
    assert "modules=" not in message
    assert "?" not in message
    assert "http://query1.finance.yahoo.com/v10/finance/quoteSummary/RELIANCE.NS" in message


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


# --------------------------------------------------------------------------- NSE (Task 4)


_NSE_ROOT = "https://www.nseindia.com/"
_NSE_API_URL = "https://www.nseindia.com/api/corporate-fundamentals/v1/equity/RELIANCE"


def _nse_body(symbol="RELIANCE", **row_overrides):
    """One corporate-fundamentals row, in the shape NSE answers today.

    NSE serves the numbers as strings, which is why the provider coerces rather
    than trusting ``isinstance(value, int)``.
    """
    row = {
        "series": "EQ",
        "paidupValue": "10",
        "totalOIShares": "6770988900",
        "floatShares": "6637879195",
        "isin": "INE002A01018",
    }
    row.update(row_overrides)
    return {"data": {"symbol": symbol, "equityOIS": [row]}}


def _nse_transport(body, seen=None):
    """Transport returning ``body`` (dict or raw bytes) for every call.

    The cookie seed lives on the *default* transport only, so an injected one is
    called once per symbol; ``seen`` pins that down instead of letting a stray
    seed call hide inside a fake that answers anything.
    """
    payload = json.dumps(body).encode() if isinstance(body, dict) else body

    def transport(url: str, headers: dict[str, str]) -> bytes:
        if seen is not None:
            seen.append(url)
        return payload

    return transport


class _OpenerResponse:
    """Stand-in for the object ``OpenerDirector.open`` yields."""

    def __init__(self, body=b"{}"):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_nse_maps_shares_float_face_value_isin():
    seen: list[str] = []
    provider = NSEFundamentalsProvider(transport=_nse_transport(_nse_body(), seen))
    snaps = provider.fetch([_iid("RELIANCE")])
    assert len(snaps) == 1
    s = snaps[0]
    # exactly one fetch, at the corporate-fundamentals URL, for the payload fed in
    assert seen == [_NSE_API_URL]
    assert s.shares_outstanding == 6_770_988_900
    assert s.float_shares == 6_637_879_195
    assert s.face_value == Decimal("10")
    assert s.isin == "INE002A01018"
    assert s.source == "nse"
    assert s.as_of == date.today()


def test_nse_skips_non_equity_and_wrong_exchange_before_the_transport():
    def never(url: str, headers: dict[str, str]) -> bytes:
        raise AssertionError("filtered ids must never reach the transport")

    provider = NSEFundamentalsProvider(transport=never)
    assert provider.fetch([InstrumentId.index("IDX", "NIFTY")]) == []
    # corporate-fundamentals is an NSE surface; a BSE row has no business here.
    assert provider.fetch([InstrumentId.equity("BSE", "RELIANCE")]) == []


@pytest.mark.parametrize("exc", [OSError("blocked"), ValueError("not json"), TimeoutError()])
def test_nse_degrades_to_miss_when_the_transport_raises(exc):
    def boom(url: str, headers: dict[str, str]) -> bytes:
        raise exc

    assert NSEFundamentalsProvider(transport=boom).fetch([_iid()]) == []


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"null",
        b"[]",
        b'{"data": "oops"}',
        b'{"data": {"equityOIS": "oops"}}',
        b'{"data": {"equityOIS": ["x"]}}',
        b'{"data": {"equityOIS": {"RELIANCE": {}}}}',
        b'{"data": {"equityOIS": []}}',
    ],
)
def test_nse_degrades_to_miss_on_malformed_bodies(body):
    # Valid JSON that is not the expected shape must not escape ``fetch`` — the
    # rows[0]/row.get handling has to sit inside the same try as the parse.
    assert NSEFundamentalsProvider(transport=_nse_transport(body)).fetch([_iid()]) == []


@pytest.mark.parametrize("field", ["floatShares", "totalOIShares"])
def test_nse_does_not_coerce_a_bool_share_count(field):
    # bool is a subclass of int: without the guard ``true`` becomes 1 and the
    # domain snapshot stops it from being a miss.
    body = {"data": {"equityOIS": [{field: True}]}}
    assert NSEFundamentalsProvider(transport=_nse_transport(body)).fetch([_iid()]) == []


@pytest.mark.parametrize("value", ["abc", "", "1,000", None])
def test_nse_degrades_a_non_numeric_share_string_to_no_snapshot(value):
    body = {"data": {"equityOIS": [{"totalOIShares": value}]}}
    assert NSEFundamentalsProvider(transport=_nse_transport(body)).fetch([_iid()]) == []


def test_nse_keeps_the_row_when_only_one_field_is_unparseable():
    # "²" passes str.isdigit() and then raises inside int(); the digit check is
    # isdecimal so one unusable field costs that field, not the whole row.
    body = {"data": {"equityOIS": [{"totalOIShares": "²", "floatShares": "100"}]}}
    snaps = NSEFundamentalsProvider(transport=_nse_transport(body)).fetch([_iid()])
    assert [(s.shares_outstanding, s.float_shares) for s in snaps] == [(None, 100)]


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_nse_degrades_non_finite_share_counts(value):
    body = {"data": {"equityOIS": [{"totalOIShares": value}]}}
    assert NSEFundamentalsProvider(transport=_nse_transport(body)).fetch([_iid()]) == []


def test_nse_keeps_an_oversized_integer_share_count():
    # Proves the finiteness guard is float-scoped: math.isfinite() itself
    # overflows on an int this large, and a real (if absurd) count stays a record.
    body = {"data": {"equityOIS": [{"totalOIShares": 10**400}]}}
    snaps = NSEFundamentalsProvider(transport=_nse_transport(body)).fetch([_iid()])
    assert [s.shares_outstanding for s in snaps] == [10**400]


def test_nse_never_fabricates_a_snapshot_without_a_share_count():
    # face value and ISIN alone are not a fundamentals record.
    body = {"data": {"equityOIS": [{"paidupValue": "10", "isin": "INE002A01018"}]}}
    assert NSEFundamentalsProvider(transport=_nse_transport(body)).fetch([_iid()]) == []


def test_nse_strips_text_fields():
    padded = NSEFundamentalsProvider(
        transport=_nse_transport(
            {"data": {"equityOIS": [{"totalOIShares": "100", "isin": " IN00 "}]}}
        )
    ).fetch([_iid()])
    assert [s.isin for s in padded] == ["IN00"]
    blank = NSEFundamentalsProvider(
        transport=_nse_transport({"data": {"equityOIS": [{"totalOIShares": "100", "isin": "   "}]}})
    ).fetch([_iid()])
    assert [s.isin for s in blank] == [None]


@pytest.mark.parametrize(
    "value",
    # NSE serves the literal string "NaN" for a missing numeric, and ``Decimal``
    # accepts "NaN"/"Infinity" happily — the guard has to be on the value, not the type.
    ["abc", "", float("nan"), "NaN", "Infinity", "-Infinity"],
)
def test_nse_degrades_an_unparseable_face_value_to_none(value):
    snaps = NSEFundamentalsProvider(
        transport=_nse_transport(
            {"data": {"equityOIS": [{"totalOIShares": "100", "paidupValue": value}]}}
        )
    ).fetch([_iid()])
    assert len(snaps) == 1
    assert snaps[0].face_value is None


def test_nse_declares_and_satisfies_the_contract():
    provider = NSEFundamentalsProvider(transport=_nse_transport(b"{}"))
    assert provider.name == "nse"
    assert provider.supports("shares_outstanding")
    assert provider.supports("float_shares")
    assert provider.supports("face_value")
    assert provider.supports("isin")
    assert not provider.supports("sector")
    # isinstance, not issubclass: the Protocol carries the non-method ``name`` member.
    assert isinstance(provider, FundamentalsProvider)


def test_nse_default_transport_is_bound_to_a_cookie_aware_opener():
    provider = NSEFundamentalsProvider()
    # ``urlopen`` installs no HTTPCookieProcessor, so a stateless transport can
    # never carry the root-page cookies the API-rejecting cookieless hit costs.
    assert provider._transport.__self__ is provider
    assert any(isinstance(h, urllib.request.HTTPCookieProcessor) for h in provider._opener.handlers)


def test_nse_default_transport_seeds_cookies_before_the_first_api_call(monkeypatch):
    provider = NSEFundamentalsProvider(timeout=7.5)
    calls: list[tuple[str, object]] = []

    def fake_open(req, *args, **kwargs):
        calls.append((req.full_url, kwargs.get("timeout")))
        return _OpenerResponse(b'{"data": {"equityOIS": [{"totalOIShares": "100"}]}}')

    monkeypatch.setattr(provider._opener, "open", fake_open)
    assert provider._transport(_NSE_API_URL, {"Referer": _NSE_ROOT}) == (
        b'{"data": {"equityOIS": [{"totalOIShares": "100"}]}}'
    )
    assert [url for url, _ in calls] == [_NSE_ROOT, _NSE_API_URL]
    assert {timeout for _, timeout in calls} == {7.5}
    # one seed per instance, not one per symbol
    provider._transport(_NSE_API_URL, {})
    assert len(calls) == 3


def test_nse_default_transport_keeps_error_bodies_and_refuses_non_https(monkeypatch):
    provider = NSEFundamentalsProvider()

    def fake_open(req, *args, **kwargs):
        if req.full_url == _NSE_ROOT:
            return _OpenerResponse(b"<html>gate</html>")
        raise urllib.error.HTTPError(
            req.full_url, 403, "Forbidden", {}, BytesIO(b'{"data": {"equityOIS": []}}')
        )

    monkeypatch.setattr(provider._opener, "open", fake_open)
    # A 403 on the API is a response, not an abort: it carries a body worth
    # parsing (or failing to parse) and the cookies the next call needs.
    assert provider._transport(_NSE_API_URL, {}) == b'{"data": {"equityOIS": []}}'

    def no_network(*args, **kwargs):
        raise AssertionError("a non-https url must never be fetched")

    guarded = NSEFundamentalsProvider()
    monkeypatch.setattr(guarded._opener, "open", no_network)
    with pytest.raises(ValueError):
        guarded._transport("http://www.nseindia.com/api/corporate-fundamentals", {})


def test_nse_survives_a_failed_cookie_seed_and_says_so_once(monkeypatch, caplog):
    provider = NSEFundamentalsProvider()

    def fake_open(req, *args, **kwargs):
        if req.full_url == _NSE_ROOT:
            raise OSError("connection reset")
        return _OpenerResponse(b'{"data": {"equityOIS": [{"totalOIShares": "100"}]}}')

    monkeypatch.setattr(provider._opener, "open", fake_open)
    with caplog.at_level(logging.WARNING):
        snaps = provider.fetch([_iid("RELIANCE"), _iid("TATAMOTORS")])
    # The API call is still worth attempting, and a broken seed is not a miss.
    assert [s.shares_outstanding for s in snaps] == [100, 100]
    assert provider._seeded is False  # a transient root failure is retried, not remembered
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1


# ------------------------------------------------------- Task 4 review fix round
#
# ``OpenerDirector.do_open`` wraps only the OSErrors raised by ``h.request()`` into
# ``URLError``. Whatever ``h.getresponse()`` raises on a truncated or garbage status
# line — BadStatusLine, ImproperStatusLine, IncompleteRead, LineTooLong, all
# ``http.client.HTTPException`` and none of them an OSError — re-raises as-is, so it
# escaped the "never break the caller, degrade to a miss" contract.


def test_yahoo_degrades_to_miss_on_an_http_protocol_error():
    def boom(url: str, headers: dict[str, str]) -> bytes:
        raise http.client.IncompleteRead(b"")

    assert YahooFundamentalsProvider(transport=boom).fetch([_iid()]) == []


def test_nse_degrades_to_miss_on_an_http_protocol_error():
    def boom(url: str, headers: dict[str, str]) -> bytes:
        raise http.client.IncompleteRead(b"")

    assert NSEFundamentalsProvider(transport=boom).fetch([_iid()]) == []


def test_nse_survives_a_broken_cookie_seed_response_and_says_so_once(monkeypatch, caplog):
    provider = NSEFundamentalsProvider()

    def fake_open(req, *args, **kwargs):
        if req.full_url == _NSE_ROOT:
            raise http.client.BadStatusLine("garbage status line")
        return _OpenerResponse(b'{"data": {"equityOIS": [{"totalOIShares": "100"}]}}')

    monkeypatch.setattr(provider._opener, "open", fake_open)
    with caplog.at_level(logging.WARNING):
        snaps = provider.fetch([_iid("RELIANCE"), _iid("TATAMOTORS")])
    # The seed carries the same contract as the OSError case above: a root response
    # that dies mid-status-line is a degraded seed, not an exception for the caller,
    # and it is retried per symbol rather than remembered.
    assert [s.shares_outstanding for s in snaps] == [100, 100]
    assert provider._seeded is False
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1


def test_yahoo_sends_the_headers_the_endpoints_need(monkeypatch):
    seen: list[tuple[str, dict[str, str]]] = []

    def recording(url: str, headers: dict[str, str]) -> bytes:
        seen.append((url, headers))
        return _summary({"floatShares": {"raw": 10}}) if "quoteSummary" in url else b"crumb"

    YahooFundamentalsProvider(transport=recording).fetch([_iid()])
    assert [h for url, h in seen if "quoteSummary" in url] == [{"Accept": "application/json"}]

    provider = YahooFundamentalsProvider()
    requests: list[urllib.request.Request] = []

    def fake_open(req, *args, **kwargs):
        requests.append(req)
        return _OpenerResponse(b"{}")

    monkeypatch.setattr(provider._opener, "open", fake_open)
    provider._transport(
        "https://query1.finance.yahoo.com/v10/finance/quoteSummary/RELIANCE.NS",
        {"Accept": "application/json"},
    )
    sent = _sent_headers(requests[0])
    # A stock urllib UA is what gets the handshake blocked in the first place.
    assert sent["user-agent"] == _UA
    assert sent["accept"] == "application/json"


def test_nse_sends_the_headers_nse_needs(monkeypatch):
    seen: list[dict[str, str]] = []

    def recording(url: str, headers: dict[str, str]) -> bytes:
        seen.append(headers)
        return json.dumps(_nse_body())

    NSEFundamentalsProvider(transport=recording).fetch([_iid()])
    # corporate-fundamentals is referer-gated, so the fetch path asks for it by name.
    assert seen == [{"Referer": _NSE_ROOT}]

    provider = NSEFundamentalsProvider()
    requests: list[urllib.request.Request] = []

    def fake_open(req, *args, **kwargs):
        requests.append(req)
        return _OpenerResponse(b'{"data": {"equityOIS": [{"totalOIShares": "100"}]}}')

    monkeypatch.setattr(provider._opener, "open", fake_open)
    provider.fetch([_iid()])
    seed = next(r for r in requests if r.full_url == _NSE_ROOT)
    api = next(r for r in requests if r.full_url == _NSE_API_URL)
    assert _sent_headers(seed)["user-agent"] == _UA
    assert _sent_headers(seed)["accept"].startswith("text/html")
    sent = _sent_headers(api)
    assert sent["referer"] == _NSE_ROOT
    assert sent["user-agent"] == _UA
    assert sent["accept"] == "application/json"
    # gzip would reach json.loads as binary and turn a live endpoint into a silent miss.
    assert sent["accept-encoding"] == "identity"


def test_yahoo_logs_a_per_symbol_miss(caplog):
    provider = YahooFundamentalsProvider(transport=_quote(b"{}"))
    with caplog.at_level(logging.DEBUG):
        assert provider.fetch([_iid()]) == []
    # A miss has to be attributable to a symbol, or a dead endpoint looks like a
    # universe with no data.
    assert any(r.levelno == logging.DEBUG and "RELIANCE" in r.getMessage() for r in caplog.records)


def test_nse_logs_a_per_symbol_miss(caplog):
    provider = NSEFundamentalsProvider(transport=_nse_transport(b"{}"))
    with caplog.at_level(logging.DEBUG):
        assert provider.fetch([_iid()]) == []
    assert any(r.levelno == logging.DEBUG and "RELIANCE" in r.getMessage() for r in caplog.records)


# --------------------------------------------------------------------------- Task 5


def test_build_providers_flags():
    assert [p.name for p in build_providers()] == ["yahoo", "nse"]
    assert [p.name for p in build_providers(yahoo_enabled=False)] == ["nse"]
    assert build_providers(yahoo_enabled=False, nse_enabled=False) == []


def test_merge_prefers_nse_authoritative_fields():
    y = FundamentalsSnapshot(
        InstrumentId.equity("NSE", "RELIANCE"),
        _date(2026, 11, 1),
        "yahoo",
        float_shares=111,
        sector="Energy",
        industry="O&G",
    )
    n = FundamentalsSnapshot(
        InstrumentId.equity("NSE", "RELIANCE"),
        _date(2026, 11, 2),
        "nse",
        float_shares=999,
        shares_outstanding=5000,
        face_value=_Decimal("10"),
        isin="INE002A01018",
    )
    m = merge_snapshots([y, n])
    assert m.float_shares == 999  # NSE authoritative
    assert m.sector == "Energy"  # only Yahoo has it
    assert m.industry == "O&G"
    assert m.shares_outstanding == 5000
    assert m.face_value == _Decimal("10")
    assert m.isin == "INE002A01018"
    assert m.as_of == _date(2026, 11, 2)  # newest effective date
    assert m.source == "yahoo+nse"


def test_merge_prefers_yahoo_for_sector_and_industry_even_from_nse():
    # The descriptive pair is Yahoo's clause of the priority table: an nse row that
    # happens to carry sector/industry must still lose to the yahoo values, so
    # flipping the preferred source at ("sector", "industry") has to go red here.
    n = FundamentalsSnapshot(
        _iid(),
        _date(2026, 11, 2),
        "nse",
        shares_outstanding=5000,
        sector="Energy OTC",
        industry="Diversified",
    )
    y = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="Energy", industry="O&G")
    m = merge_snapshots([n, y])
    assert m.sector == "Energy"
    assert m.industry == "O&G"
    assert m.shares_outstanding == 5000  # nse keeps its own authoritative fields
    assert m.as_of == _date(2026, 11, 2)
    assert m.source == "nse+yahoo"  # join follows input order, not field priority


def test_merge_yahoo_only_float_when_nse_absent():
    y = FundamentalsSnapshot(
        InstrumentId.equity("NSE", "T"),
        _date(2026, 11, 1),
        "yahoo",
        float_shares=100,
        sector="Tech",
    )
    m = merge_snapshots([y])
    assert m.float_shares == 100 and m.source == "yahoo"


def test_merge_empty_returns_none():
    assert merge_snapshots([]) is None


# --- registry: injected instances reach the caller, flags still govern ---------


class _FakeProvider:
    """Stand-in for a Task 7 fake / a future third provider."""

    name = "fake"

    def supports(self, capability: str) -> bool:
        return False

    def fetch(self, ids):
        return []


def test_build_providers_uses_injected_instances():
    fake = _FakeProvider()
    assert build_providers(yahoo=fake, nse_enabled=False) == [fake]
    # The flag, not the injection, is the switch: a disabled provider stays out even
    # when an instance was handed in.
    assert build_providers(yahoo_enabled=False, yahoo=fake, nse=fake) == [fake]


# --- merge: sources outside yahoo/nse must not vanish -------------------------


def test_merge_unknown_source_fills_a_field_no_one_else_has():
    y = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="Energy")
    n = FundamentalsSnapshot(_iid(), _date(2026, 11, 2), "nse", shares_outstanding=5000)
    b = FundamentalsSnapshot(_iid(), _date(2026, 11, 3), "broker", float_shares=4242)
    m = merge_snapshots([y, n, b])
    # Neither yahoo nor nse carried a float here; dropping the unknown source would
    # silently lose the only float on the table.
    assert m.float_shares == 4242
    assert m.shares_outstanding == 5000
    assert m.sector == "Energy"
    assert m.source == "yahoo+nse+broker"
    assert m.as_of == _date(2026, 11, 3)


def test_merge_unknown_source_does_not_outrank_nse():
    n = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "nse", float_shares=999)
    b = FundamentalsSnapshot(_iid(), _date(2026, 12, 31), "broker", float_shares=1)
    m = merge_snapshots([b, n])
    assert m.float_shares == 999  # NSE authoritative regardless of position
    assert m.source == "nse"  # the loser is not a contributor
    assert m.as_of == _date(2026, 11, 1)  # and its date does not leak via max()


def test_merge_unknown_sources_resolve_in_input_order():
    # Two unknowns both contesting a field the primary rows lack: the first-listed
    # one wins the field, and the source join still follows input order even though
    # the second unknown contributed a different field.
    y = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="Energy")
    a = FundamentalsSnapshot(
        _iid(), _date(2026, 11, 2), "broker_a", isin="INE002A01018", float_shares=111
    )
    b = FundamentalsSnapshot(
        _iid(), _date(2026, 11, 3), "broker_b", isin="INE009A01011", industry="Refining"
    )
    m = merge_snapshots([y, a, b])
    assert m.isin == "INE002A01018"  # neither nse nor yahoo carries it; first-listed unknown wins
    assert m.float_shares == 111
    assert m.industry == "Refining"  # b loses isin but still contributes, so it joins source
    assert m.source == "yahoo+broker_a+broker_b"
    assert m.as_of == _date(2026, 11, 3)


# --- merge: duplicate same-source snapshots resolve to the newest -------------


def test_merge_duplicate_source_newest_as_of_wins():
    stale = FundamentalsSnapshot(
        _iid(), _date(2026, 10, 1), "yahoo", float_shares=111, sector="Old", industry="OldInd"
    )
    fresh = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="New")
    n = FundamentalsSnapshot(_iid(), _date(2026, 11, 2), "nse", shares_outstanding=5)
    m = merge_snapshots([stale, fresh, n])
    assert m.sector == "New"
    # The whole stale row loses, not just the field the fresh one re-states: a value
    # from 2026-10-01 published under as_of 2026-11-02 would be a lie about staleness.
    assert m.industry is None
    assert m.float_shares is None
    assert m.source == "yahoo+nse"
    assert m.as_of == _date(2026, 11, 2)


def test_merge_duplicate_same_source_equal_as_of_keeps_first_listed():
    # Replacement is strictly-newer (`>`), so with equal as_of the earlier-listed
    # row survives WHOLE: flipping that to `>=` must go red here.
    first = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="First")
    second = FundamentalsSnapshot(
        _iid(), _date(2026, 11, 1), "yahoo", sector="Second", float_shares=7
    )
    m = merge_snapshots([first, second])
    assert m.sector == "First"
    assert m.float_shares is None  # the loser is dropped whole, not field by field
    assert m.source == "yahoo"
    assert m.as_of == _date(2026, 11, 1)


# --- merge: only contributing snapshots set source and as_of ------------------


def test_merge_ignores_snapshot_that_contributes_nothing():
    empty = FundamentalsSnapshot(_iid(), _date(2026, 12, 31), "nse")
    y = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", float_shares=100, sector="Tech")
    m = merge_snapshots([empty, y])
    assert m.source == "yahoo"
    assert m.as_of == _date(2026, 11, 1)
    assert m.float_shares == 100
    assert m.shares_outstanding is None


def test_merge_all_unusable_returns_none():
    # A row with nothing in any of the six mergeable fields is not a record.
    assert merge_snapshots([FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "nse")]) is None


def test_merge_filters_none_entries():
    y = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="Tech")
    # The signature promises snapshots-or-None, so a caller that stitched together
    # partial provider results may hand over Nones; they must not poison the merge.
    assert merge_snapshots([None, y]).source == "yahoo"


# --- merge: one call, one instrument -----------------------------------------


def test_merge_rejects_mixed_instrument_ids():
    a = FundamentalsSnapshot(_iid("RELIANCE"), _date(2026, 11, 1), "yahoo", sector="Energy")
    b = FundamentalsSnapshot(_iid("TATAMOTORS"), _date(2026, 11, 1), "nse", shares_outstanding=1)
    # Pin the whole contract, not one name: the message names both instruments and
    # says why (a per-instrument call), so "RELIANCE" alone would survive a swap.
    with pytest.raises(ValueError, match=r"one instrument.*RELIANCE and .*TATAMOTORS"):
        merge_snapshots([a, b])


# --- fix round 2: zero/blank is absent, and yahoo ranks first in the float chain
#
# ``_as_int`` passes NSE's ``"0"`` straight through, so a field predicate of merely
# "is not None" let a zero publish over a real value from the other source. In merge
# terms a value is absent when it is None, blank, or a number <= 0.
_YAHOO_RANKED_FIELDS = ("sector", "industry")  # fields whose first-ranked source is yahoo


def test_merge_zero_float_from_nse_does_not_mask_yahoo_float():
    n = FundamentalsSnapshot(
        _iid(), _date(2026, 11, 2), "nse", float_shares=0, shares_outstanding=5000
    )
    y = FundamentalsSnapshot(
        _iid(), _date(2026, 11, 1), "yahoo", float_shares=123, shares_outstanding=9999
    )
    m = merge_snapshots([n, y])
    assert m.float_shares == 123  # the zero loses instead of winning by rank
    assert m.shares_outstanding == 5000  # a real NSE number still outranks Yahoo
    assert m.source == "nse+yahoo"
    assert m.as_of == _date(2026, 11, 2)


@pytest.mark.parametrize(
    ("field", "poison", "real"),
    [
        ("float_shares", 0, 123),
        ("float_shares", -5, 123),
        ("shares_outstanding", 0, 4567),
        ("face_value", _Decimal("0"), _Decimal("10")),
        ("face_value", _Decimal("NaN"), _Decimal("10")),
        ("face_value", _Decimal("Infinity"), _Decimal("10")),
        ("isin", "", "INE002A01018"),
        ("isin", "   ", "INE002A01018"),
        ("sector", "", "Energy"),
        ("sector", "   ", "Energy"),
        ("industry", "", "Refining"),
    ],
)
def test_merge_absent_value_never_outranks_a_real_one(field, poison, real):
    # The poison always sits in the source this field ranks FIRST, so the only thing
    # that can make the real value win is the absent-value rule, not the ranking.
    ranked, other = ("yahoo", "nse") if field in _YAHOO_RANKED_FIELDS else ("nse", "yahoo")
    m = merge_snapshots(
        [
            FundamentalsSnapshot(_iid(), _date(2026, 11, 2), ranked, **{field: poison}),
            FundamentalsSnapshot(_iid(), _date(2026, 11, 1), other, **{field: real}),
        ]
    )
    assert getattr(m, field) == real


def test_merge_zero_only_snapshot_is_not_a_record():
    # Nothing usable survived the absent-value rule, so this is a miss, not a row of
    # zeros the store would happily publish.
    assert (
        merge_snapshots([FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "nse", float_shares=0)])
        is None
    )


def test_merge_unknown_source_beats_yahoo_on_the_other_nse_fields():
    # float_shares is the only field with a second ranked source; listing yahoo in any
    # other chain would flip these three to Yahoo's values.
    b = FundamentalsSnapshot(
        _iid(),
        _date(2026, 11, 1),
        "broker",
        shares_outstanding=10,
        face_value=_Decimal("1"),
        isin="INE002A01018",
    )
    y = FundamentalsSnapshot(
        _iid(),
        _date(2026, 11, 2),
        "yahoo",
        shares_outstanding=20,
        face_value=_Decimal("2"),
        isin="INE009A01011",
    )
    m = merge_snapshots([b, y])
    assert m.shares_outstanding == 10
    assert m.face_value == _Decimal("1")
    assert m.isin == "INE002A01018"


def test_merge_float_fallback_ranks_yahoo_above_an_earlier_unknown_source():
    b = FundamentalsSnapshot(
        _iid(), _date(2026, 11, 3), "broker", float_shares=10, isin="INE002A01018"
    )
    y = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", float_shares=20)
    m = merge_snapshots([b, y])
    assert m.float_shares == 20  # yahoo is the float fallback, ahead of input order
    assert m.isin == "INE002A01018"  # the unknown row still fills what yahoo lacks
    assert m.source == "broker+yahoo"  # the join stays in input order
    assert m.as_of == _date(2026, 11, 3)


def test_merge_zero_only_duplicate_is_not_mourned_as_a_lost_value(caplog):
    # The stale-drop debug log uses the same absent rule as the merge: a dropped row
    # whose unique value was a zero cost the merge nothing.
    stale = FundamentalsSnapshot(_iid(), _date(2026, 10, 1), "yahoo", float_shares=0)
    fresh = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="Energy")
    with caplog.at_level(logging.DEBUG):
        m = merge_snapshots([stale, fresh])
    assert m.float_shares is None
    assert not any("uniquely held" in r.getMessage() for r in caplog.records)


def test_merge_real_unique_value_of_a_dropped_duplicate_is_still_logged(caplog):
    stale = FundamentalsSnapshot(_iid(), _date(2026, 10, 1), "yahoo", float_shares=4242)
    fresh = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="Energy")
    with caplog.at_level(logging.DEBUG):
        merge_snapshots([stale, fresh])
    assert any("uniquely held float_shares" in r.getMessage() for r in caplog.records)


# --- fix round 3: a non-finite number is absent, and the check precedes ordering --
#
# The stated Decimal-NaN safety was fiction: a Decimal NaN raises InvalidOperation on
# BOTH ordered comparisons, `not Decimal("NaN") > 0` included, so a NaN face value
# aborted the merge instead of losing to the real value. float has the opposite
# failure: NaN compares False either way and inf compares True, so an infinity used to
# count as a contribution. The rule is now sign-independent: non-finite is absent.


@pytest.mark.parametrize("poison", [_Decimal("NaN"), _Decimal("Infinity"), _Decimal("-Infinity")])
def test_merge_non_finite_face_value_yields_to_the_real_one(poison):
    n = FundamentalsSnapshot(_iid(), _date(2026, 11, 2), "nse", face_value=poison)
    b = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "broker", face_value=_Decimal("10"))
    m = merge_snapshots([n, b])
    assert m.face_value == _Decimal("10")
    # A row that supplied nothing is neither named in the join nor allowed to pull
    # the effective date forward, even though it outranks the contributor by source.
    assert m.source == "broker"
    assert m.as_of == _date(2026, 11, 1)


def test_merge_row_whose_only_value_is_a_nan_is_not_a_record():
    # A provider that parses a literal "NaN" keeps a Decimal NaN (the domain coerces
    # face_value through Decimal(str(...)), which accepts it), so this reaches the
    # merge as a real row. Nothing usable in it means a miss, not a nonsense row.
    assert (
        merge_snapshots(
            [FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "nse", face_value=_Decimal("NaN"))]
        )
        is None
    )


def test_merge_non_finite_only_duplicate_is_not_mourned_as_a_lost_value(caplog):
    # The stale-drop log shares the merge's predicate, so a NaN the merge discards is
    # not reported as lost data.
    stale = FundamentalsSnapshot(_iid(), _date(2026, 10, 1), "yahoo", face_value=_Decimal("NaN"))
    fresh = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="Energy")
    with caplog.at_level(logging.DEBUG):
        m = merge_snapshots([stale, fresh])
    assert m.face_value is None
    assert not any("uniquely held" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("poison", [float("nan"), float("inf"), float("-inf")])
def test_is_absent_treats_non_finite_floats_as_absent(poison):
    # Pinned on the helper rather than on a merge: FundamentalsSnapshot keeps
    # float_shares/shares_outstanding int-only and coerces face_value to Decimal, so a
    # float cannot ride into merge_snapshots on a real row. The rule is numeric, not
    # Decimal-specific, and the float half is the silent one (no exception to betray
    # it), so it needs its own pin.
    assert is_absent(poison) is True


def test_absent_still_answers_for_everything_that_is_not_non_finite():
    # The non-finite guard must not widen "absent": what round 2 decided for None,
    # blank strings and finite numbers stands unchanged. The huge Decimal is the one
    # that pins the branch itself — a finite test routed through ``math.isfinite``
    # converts to float and calls ``Decimal("1E+400")`` non-finite, deleting a real
    # share count, so the exact ``Decimal.is_finite`` is what has to be used here.
    assert is_absent(None)
    assert is_absent("")
    assert is_absent("   ")
    assert is_absent(0)
    assert is_absent(-5)
    assert is_absent(_Decimal("0"))
    assert not is_absent(1)
    assert not is_absent(1.5)
    assert not is_absent(_Decimal("10"))
    assert not is_absent(_Decimal("1E+400"))
    assert not is_absent("INE002A01018")


# ------------------------------------------------------------------ coalesce (F2)


def test_coalesce_without_a_new_row_returns_none():
    """A failed fill must not be dressed up as fresh data.

    ``coalesce`` answers "what do we persist from this fill", never "what do we know
    about this instrument" — returning *stored* here would republish a months-old row
    behind ``cached=False`` and hide the provider outage the caller is tracking.
    """
    stored = FundamentalsSnapshot(
        _iid(), _date(2026, 1, 1), "nse", float_shares=100, shares_outstanding=1000
    )
    assert coalesce(None, stored) is None
    assert coalesce(None, None) is None


def test_coalesce_fills_only_what_the_new_row_lacks():
    """The stored superset survives a partial fill, field by field.

    The store keeps one latest row per instrument, so persisting a Yahoo-only merge
    would DELETE NSE's share counts and face value. Only genuinely absent fields move
    across; ``as_of`` and ``source`` stay the new row's, because the fresh fill date is
    what the staleness window is measured against.
    """
    new = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", float_shares=100)
    stored = FundamentalsSnapshot(
        _iid(),
        _date(2026, 1, 1),
        "nse",
        float_shares=999,
        shares_outstanding=6_770_988_900,
        face_value=_Decimal("10.00"),
        sector="Energy",
        industry="Refining",
        isin="INE002A01018",
    )
    out = coalesce(new, stored)
    assert out is not None
    assert out.float_shares == 100  # the fresh value wins
    assert out.shares_outstanding == 6_770_988_900
    assert out.face_value == _Decimal("10.00")
    assert out.sector == "Energy"
    assert out.industry == "Refining"
    assert out.isin == "INE002A01018"
    assert out.as_of == _date(2026, 11, 1)  # not re-stamped with the stored date
    assert out.source == "yahoo"  # still says who actually supplied this capture
    assert out.instrument_id == _iid()


def test_coalesce_leaves_a_complete_new_row_alone():
    new = FundamentalsSnapshot(
        _iid(),
        _date(2026, 11, 1),
        "yahoo+nse",
        float_shares=100,
        shares_outstanding=1000,
        face_value=_Decimal("10"),
        sector="Energy",
        industry="Refining",
        isin="INE002A01018",
    )
    stored = FundamentalsSnapshot(
        _iid(), _date(2026, 1, 1), "nse", float_shares=999, sector="Old", isin="INEXXX"
    )
    out = coalesce(new, stored)
    assert out is not None
    assert (out.float_shares, out.sector, out.isin) == (100, "Energy", "INE002A01018")
    assert (out.shares_outstanding, out.face_value, out.industry) == (
        1000,
        _Decimal("10"),
        "Refining",
    )


def test_coalesce_treats_a_placeholder_zero_as_absent():
    """Same absence rule as the merge: a stored ``0`` is not worth carrying over."""
    new = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="Energy")
    stored = FundamentalsSnapshot(
        _iid(), _date(2026, 1, 1), "nse", float_shares=0, shares_outstanding=7, sector="  "
    )
    out = coalesce(new, stored)
    assert out is not None
    assert out.float_shares is None
    assert out.sector == "Energy"
    assert out.shares_outstanding == 7


def test_coalesce_without_a_stored_row_returns_the_new_one():
    new = FundamentalsSnapshot(_iid(), _date(2026, 11, 1), "yahoo", sector="Energy")
    assert coalesce(new, None) == new


def test_coalesce_does_not_cross_instruments():
    """A mis-grouped call must not leak another company's share count."""
    new = FundamentalsSnapshot(_iid("TCS"), _date(2026, 11, 1), "yahoo", sector="IT")
    stored = FundamentalsSnapshot(
        _iid("RELIANCE"), _date(2026, 1, 1), "nse", shares_outstanding=6_770_988_900
    )
    out = coalesce(new, stored)
    assert out is not None
    assert out.shares_outstanding is None
    assert out.instrument_id == _iid("TCS")


# --------------------------------------------------------------------- live (opt-in)
#
# Everything above is hermetic. This one test hits Yahoo over the real network:
# it proves the crumb handshake, headers and parse path survive the live
# endpoint, which no fake transport can. Excluded from CI via -m "not live".


@pytest.mark.live
def test_live_yahoo_float_reliance():  # excluded from CI via -m "not live"
    snaps = YahooFundamentalsProvider().fetch([InstrumentId.equity("NSE", "RELIANCE")])
    assert snaps and snaps[0].float_shares and snaps[0].float_shares > 0

"""Yahoo reference-data provider: free float + sector/industry.

Unofficial API; kept off the hot path by store-first reads. The cookie+crumb
handshake and quoting live behind an injectable ``transport`` so tests never hit
the network and the real fetch stays a single small function.

The default transport is a bound method over one per-instance opener built with an
``HTTPCookieProcessor``: ``urllib.request.urlopen`` installs no cookie jar, so the
A3 cookie the crumb endpoint requires would be discarded on every call.
"""

from __future__ import annotations

import http.client
import http.cookiejar
import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from datetime import date

from tradex_domain.enums import AssetClass
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId

_SUFFIX = {"NSE": ".NS", "BSE": ".BO"}
_MODULES = "defaultKeyStatistics,summaryProfile"
_UA = "Mozilla/5.0 (compatible; TradeXFundamentals/1.0)"
_SUPPORTS = frozenset({"float_shares", "sector", "industry"})

log = logging.getLogger(__name__)

Transport = Callable[[str, dict[str, str]], bytes]


def to_yahoo_symbol(iid: InstrumentId) -> str | None:
    suffix = _SUFFIX.get(iid.exchange)
    if suffix is None or iid.asset_class is not AssetClass.EQUITY:
        return None
    return f"{iid.underlying}{suffix}"


def _raw(node: object) -> object | None:
    if isinstance(node, dict):
        return node.get("raw")
    return None


class YahooFundamentalsProvider:
    name = "yahoo"

    def __init__(self, transport: Transport | None = None, timeout: float = 10.0) -> None:
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            urllib.request.HTTPSHandler(),
        )
        self._transport = transport or self._default_transport
        self._timeout = timeout
        self._crumb: str | None = None
        self._warned_no_crumb = False

    def _default_transport(self, url: str, headers: dict[str, str]) -> bytes:
        if not url.startswith("https://"):
            # Diagnostic text only — and it must stay that way: quoteSummary URLs
            # carry the session crumb in the query, and a ValueError message lands in
            # logs. Keep scheme://host/path, drop query and fragment entirely.
            parts = urllib.parse.urlsplit(url)
            where = (
                f"{parts.scheme}://{parts.netloc}{parts.path}"
                if parts.scheme or parts.netloc
                else parts.path
            )
            raise ValueError(f"yahoo transport is https-only, got {where!r}")
        req = urllib.request.Request(url, headers={**headers, "User-Agent": _UA})
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:  # noqa: S310 — https guard
                return resp.read()
        except urllib.error.HTTPError as exc:
            # Usable data, not an abort: fc.yahoo.com answers the cookie seed with a
            # 404 that still carries Set-Cookie, and a failed getcrumb/quoteSummary
            # returns a body worth parsing (or failing to parse) like any other.
            return exc.read()

    def supports(self, capability: str) -> bool:
        return capability in _SUPPORTS

    def fetch(self, ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]:
        out: list[FundamentalsSnapshot] = []
        for iid in ids:
            symbol = to_yahoo_symbol(iid)
            if symbol is None:
                continue
            snap = self._fetch_one(iid, symbol)
            if snap is None:
                # A miss has to be attributable to a symbol, or a dead endpoint and an
                # empty universe look identical in the logs.
                log.debug("yahoo fundamentals miss for %s", symbol)
            else:
                out.append(snap)
        return out

    def _fetch_one(self, iid: InstrumentId, symbol: str) -> FundamentalsSnapshot | None:
        # Everything down to the snapshot build is inside the ``try``: the contract is
        # "never break the caller, degrade to a miss", and a payload Yahoo is free to
        # reshape (null body, list node, non-dict module, NaN raw) must not escape.
        # ``shares_outstanding`` is not read at all — ``supports()`` denies it.
        try:
            crumb = self._get_crumb()
            url = (
                "https://query1.finance.yahoo.com/v10/finance/quoteSummary/"
                f"{urllib.parse.quote(symbol)}?modules={_MODULES}"
                f"&crumb={urllib.parse.quote(crumb)}"
            )
            body = json.loads(self._transport(url, {"Accept": "application/json"}))
            result = (body.get("quoteSummary") or {}).get("result") or [{}]
            node = result[0]
            stats = node.get("defaultKeyStatistics") or {}
            profile = node.get("summaryProfile") or {}
            snap = FundamentalsSnapshot(
                instrument_id=iid,
                as_of=date.today(),
                source=self.name,
                float_shares=_as_int(_raw(stats.get("floatShares"))),
                sector=_text(profile.get("sector")),
                industry=_text(profile.get("industry")),
            )
        except (
            ValueError,
            KeyError,
            TimeoutError,
            OSError,
            AttributeError,
            TypeError,
            OverflowError,
            # Same hole as nse.py: ``do_open`` only wraps the OSErrors of
            # ``h.request()``, so a BadStatusLine/IncompleteRead out of
            # ``h.getresponse()`` — raised by the crumb calls or the quote — used to
            # escape the degrade-to-miss contract.
            http.client.HTTPException,
        ):
            return None
        # A snapshot with nothing usable is not a record; treat as miss.
        return snap if snap.float_shares or snap.sector or snap.industry else None

    def _get_crumb(self) -> str:
        if self._crumb:
            return self._crumb
        self._transport("https://fc.yahoo.com", {})  # seeds the A3 cookie on the real path
        crumb = self._transport("https://query1.finance.yahoo.com/v1/test/getcrumb", {}).decode()
        crumb = crumb.strip()
        if crumb:
            self._crumb = crumb
            return crumb
        # A never-cached empty crumb means the handshake is broken, not that this
        # symbol is missing. Say so once per instance, then let each fetch miss.
        if not self._warned_no_crumb:
            self._warned_no_crumb = True
            log.warning("yahoo crumb handshake returned no crumb; fetches will degrade to misses")
        return ""


def _as_int(value: object) -> int | None:
    # bool is a subclass of int; Task 1's snapshot rejects True -> 1, so do not let a
    # stray ``{"raw": true}`` walk back in through the coercion helper.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # NaN and Infinity are accepted by json.loads; int() would raise on both. The
    # check is float-scoped because math.isfinite() itself overflows on huge ints.
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return int(value)


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None

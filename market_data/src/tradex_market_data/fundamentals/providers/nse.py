"""NSE corporate-fundamentals provider: authoritative shares/float/face-value/ISIN.

Anti-bot endpoints; driven by scheduled sync, never the hot request path. A
blocked or changed payload yields no snapshot rather than a guessed one.

The default transport mirrors ``yahoo.py``: a bound method over one per-instance
opener built with an ``HTTPCookieProcessor``. NSE answers a cookieless
``/api/corporate-fundamentals`` hit with a 403 gate page, so the cookies set by
the root page have to survive until the JSON call — ``urllib.request.urlopen``
installs no cookie jar, which would make every production fetch a silent miss.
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
from decimal import Decimal, InvalidOperation

from tradex_domain.enums import AssetClass
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId

_ROOT = "https://www.nseindia.com/"
_API = "https://www.nseindia.com/api/corporate-fundamentals/v1/equity/"
_EXCHANGES = frozenset({"NSE"})
_UA = "Mozilla/5.0 (compatible; TradeXFundamentals/1.0)"
_SUPPORTS = frozenset({"shares_outstanding", "float_shares", "face_value", "isin"})

log = logging.getLogger(__name__)

Transport = Callable[[str, dict[str, str]], bytes]


class NSEFundamentalsProvider:
    name = "nse"

    def __init__(self, transport: Transport | None = None, timeout: float = 10.0) -> None:
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            urllib.request.HTTPSHandler(),
        )
        self._transport = transport or self._default_transport
        self._timeout = timeout
        self._seeded = False
        self._warned_no_seed = False

    def supports(self, capability: str) -> bool:
        return capability in _SUPPORTS

    def fetch(self, ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]:
        out: list[FundamentalsSnapshot] = []
        for iid in ids:
            if iid.asset_class is not AssetClass.EQUITY or iid.exchange not in _EXCHANGES:
                continue
            snap = self._fetch_one(iid)
            if snap is None:
                # A miss has to be attributable to a symbol, or a dead endpoint and an
                # empty universe look identical in the logs.
                log.debug("nse fundamentals miss for %s", iid.underlying)
            else:
                out.append(snap)
        return out

    def _fetch_one(self, iid: InstrumentId) -> FundamentalsSnapshot | None:
        # As in yahoo.py, everything down to the snapshot build is inside the ``try``:
        # the contract is "never break the caller, degrade to a miss", and NSE is free
        # to reshape the body (null body, list body, ``data`` a string, ``equityOIS``
        # a list of strings) without it ever becoming invalid JSON.
        try:
            url = f"{_API}{urllib.parse.quote(iid.underlying)}"
            body = json.loads(self._transport(url, {"Referer": _ROOT}))
            rows = (body.get("data") or {}).get("equityOIS") or []
            if not rows:
                return None
            row = rows[0]
            snap = FundamentalsSnapshot(
                instrument_id=iid,
                as_of=date.today(),
                source=self.name,
                shares_outstanding=_as_int(row.get("totalOIShares")),
                float_shares=_as_int(row.get("floatShares")),
                face_value=_as_decimal(row.get("paidupValue")),
                isin=_text(row.get("isin")),
            )
        except (
            ValueError,
            KeyError,
            TimeoutError,
            OSError,
            AttributeError,
            TypeError,
            OverflowError,
            # ``do_open`` only turns the OSErrors of ``h.request()`` into URLError;
            # ``h.getresponse()`` re-raises BadStatusLine/IncompleteRead and friends
            # as-is, and a truncated NSE response is a miss like any other.
            http.client.HTTPException,
        ):
            return None
        # A row with no share count is not a record; treat it as a miss rather than
        # storing a snapshot built from face value and ISIN alone.
        return snap if snap.shares_outstanding or snap.float_shares else None

    def _default_transport(self, url: str, headers: dict[str, str]) -> bytes:
        if not url.startswith("https://"):
            raise ValueError(f"nse transport is https-only, got {url!r}")
        if not self._seeded:
            self._seed_cookies()
        req = urllib.request.Request(
            url,
            headers={
                **headers,
                "User-Agent": _UA,
                "Accept": "application/json",
                # json.loads on a gzip body is an ambiguous silent miss; ask for plain.
                "Accept-Encoding": "identity",
            },
        )
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:  # noqa: S310 — https guard
                return resp.read()
        except urllib.error.HTTPError as exc:
            # A 403/404 from NSE is data, not an abort: the gate page or reshaped
            # error body is worth parsing (or failing to parse) like any other, and
            # the jar already holds whatever Set-Cookie the error carried.
            return exc.read()

    def _seed_cookies(self) -> None:
        """One hit at the root page, before the first API call on this instance.

        The API endpoint rejects a cookieless request, so the jar has to be warm.
        A failed seed is retried for the next symbol instead of being remembered —
        but only said once per instance, because a permanently dead seed makes every
        symbol look like a data miss.
        """
        req = urllib.request.Request(
            _ROOT, headers={"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml"}
        )
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:  # noqa: S310 — https constant
                resp.read()
        except (OSError, http.client.HTTPException) as exc:  # HTTPError is an OSError; its
            # cookies still landed, and a root page cut off mid-status-line is the same
            # degraded seed — it must not turn into an exception for the caller.
            if not self._warned_no_seed:
                self._warned_no_seed = True
                log.warning("nse cookie seed failed (%s); fetches may degrade to misses", exc)
            return
        self._seeded = True


def _as_int(value: object) -> int | None:
    # bool is a subclass of int; the snapshot rejects True -> 1, so the coercion
    # helper must not reopen that door for a stray ``{"floatShares": true}``.
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # NaN/Infinity are accepted by json.loads and int() raises on both. The check
        # is float-scoped because math.isfinite() itself overflows on huge ints.
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return int(value)
    # NSE serves every number as a string ("6770988900"); a comma-grouped or otherwise
    # non-digit token is not a number we should guess at. ``isdecimal`` rather than
    # ``isdigit``: the latter admits superscripts ("²") that ``int()`` rejects, which
    # would turn one bad field into a lost row.
    if isinstance(value, str):
        text = value.strip()
        return int(text) if text.isdecimal() else None
    return None


def _as_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    # Decimal("NaN") and Decimal("Infinity") are valid Decimals, so a non-finite
    # value would reach the wire as a face value — and NSE serves the literal
    # string "NaN" for a missing numeric, which is why the guard is on the value.
    if isinstance(value, float) and not math.isfinite(value):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        d = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None

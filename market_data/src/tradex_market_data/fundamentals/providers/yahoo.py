"""Yahoo reference-data provider: free float + sector/industry.

Unofficial API; kept off the hot path by store-first reads. The cookie+crumb
handshake and quoting live behind an injectable ``transport`` so tests never hit
the network and the real fetch stays a single small function.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from datetime import date

from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId

_SUFFIX = {"NSE": ".NS", "BSE": ".BO"}
_MODULES = "defaultKeyStatistics,summaryProfile"
_UA = "Mozilla/5.0 (compatible; TradeXFundamentals/1.0)"
_SUPPORTS = frozenset({"float_shares", "sector", "industry"})

Transport = Callable[[str, dict[str, str]], bytes]


def to_yahoo_symbol(iid: InstrumentId) -> str | None:
    suffix = _SUFFIX.get(iid.exchange)
    if suffix is None or iid.asset_class.value != "EQUITY":
        return None
    return f"{iid.underlying}{suffix}"


def _default_transport(url: str, headers: dict[str, str]) -> bytes:
    req = urllib.request.Request(url, headers={**headers, "User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=10.0) as resp:  # noqa: S310 — fixed https host
        return resp.read()


def _raw(node: object) -> object | None:
    if isinstance(node, dict):
        return node.get("raw")
    return None


class YahooFundamentalsProvider:
    name = "yahoo"

    def __init__(self, transport: Transport | None = None, timeout: float = 10.0) -> None:
        self._transport = transport or _default_transport
        self._timeout = timeout
        self._crumb: str | None = None

    def supports(self, capability: str) -> bool:
        return capability in _SUPPORTS

    def fetch(self, ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]:
        out: list[FundamentalsSnapshot] = []
        for iid in ids:
            symbol = to_yahoo_symbol(iid)
            if symbol is None:
                continue
            snap = self._fetch_one(iid, symbol)
            if snap is not None:
                out.append(snap)
        return out

    def _fetch_one(self, iid: InstrumentId, symbol: str) -> FundamentalsSnapshot | None:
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
        except (ValueError, KeyError, TimeoutError, OSError):
            return None
        stats = node.get("defaultKeyStatistics") or {}
        profile = node.get("summaryProfile") or {}

        snap = FundamentalsSnapshot(
            instrument_id=iid,
            as_of=date.today(),
            source=self.name,
            float_shares=(_as_int(_raw(stats.get("floatShares")))),
            shares_outstanding=(_as_int(_raw(stats.get("sharesOutstanding")))),
            sector=_text(profile.get("sector")),
            industry=_text(profile.get("industry")),
        )
        # A snapshot with nothing usable is not a record; treat as miss.
        return snap if snap.float_shares or snap.sector or snap.industry else None

    def _get_crumb(self) -> str:
        if self._crumb is not None:
            return self._crumb
        self._transport("https://fc.yahoo.com", {})  # seeds the A3 cookie on the real path
        crumb = self._transport("https://query1.finance.yahoo.com/v1/test/getcrumb", {}).decode()
        self._crumb = crumb or ""
        return self._crumb


def _as_int(value: object) -> int | None:
    if isinstance(value, (int, float)):
        return int(value)
    return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None

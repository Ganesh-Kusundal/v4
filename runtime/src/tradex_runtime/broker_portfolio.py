"""Read-only portfolio: holdings, F&O positions and account, one entry per broker.

Every non-exclusive runtime answers for itself — no failover, because a broker
entry that carries another broker's book would be a lie. A failing broker
collapses to ``{"broker": name, "error": "<ExceptionName>"}``: the class only,
never the message, which can carry tokens or provider URLs. The failure is
booked on that broker's health too, so the next window is answered from the
bench instead of re-reading a session the last window already proved dead.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from tradex_domain.errors import (
    BudgetExhaustedError,
    CapabilityNotSupportedError,
    InstrumentNotFoundError,
)
from tradex_domain.instruments import Instrument

from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.cache import SingleFlight, TTLCache
from tradex_market_data.config import GatewayConfig
from tradex_market_data.directory import SOURCE_EXCHANGE
from tradex_market_data.errors import BadRequest
from tradex_market_data.history import to_epoch_ms
from tradex_market_data.quotes import QuoteService
from tradex_market_data.feed.router import _UNKNOWN_COOLDOWN, _cooldown_for

log = logging.getLogger(__name__)

#: One broker fan-out serves the whole window, so a polling app cannot hammer it.
PORTFOLIO_TTL_SECONDS = 15.0
CURRENCY = "INR"

#: The capability the portfolio reads are booked under. The route calls the broker
#: directly — failover would attribute one broker's book to another — so it keeps its
#: own bench: an auth-dead session is retried on the router's window for its error
#: class instead of three times per cache window forever, and ``/v1/health`` says so.
PORTFOLIO_CAPABILITY = "portfolio"

#: The failures that say nothing about whether a broker is healthy, in the same
#: classification ``MarketDataRouter.call`` applies to every other capability. A
#: spent local budget reached the broker at all, and a session without these reads
#: will not grow the methods between polls.
_UNBENCHABLE: tuple[type[BaseException], ...] = (
    BudgetExhaustedError,
    CapabilityNotSupportedError,
    InstrumentNotFoundError,
    ValueError,
)

#: Upstox reports funds per segment (equity, commodity, currency); a portfolio is
#: priced from the equity block. Every other runtime answers flat.
_FUNDS_SEGMENTS: Mapping[str, tuple[str, ...]] = {"upstox": ("equity", "available_to_trade")}

#: Candidate keys per number, in the order the providers spell them. The v2 and
#: v3 Upstox spellings differ, so both are listed. ``availabelBalance`` is Dhan's
#: own spelling, not a typo. ``total`` (Upstox v3) is last: it counts collateral
#: as spendable, so it is only used when no cash-only field is reported.
_BALANCE_KEYS = (
    "available_balance",
    "cash_available_to_trade",
    "availabelBalance",
    "availableBalance",
    "sodLimit",
    "cash",
    "total",
)
_MARGIN_KEYS = ("used_margin", "utilizedMargin", "margin_used")
_COLLATERAL_KEYS = (
    "collateral_addition",
    "collateral_available_to_trade",
    "collateral_amount",
    "collateralAmount",
    "collateral",
)
_EQUITY_KEYS = ("available_margin", "availableMargin")

#: One broker's rows that still need a price, keyed by canonical instrument id.
_Unpriced = dict[str, list[dict[str, Any]]]
#: Per broker: the ids whose rows still need a price, each one canonicalized by
#: the registry of the runtime that owns the book. ``broker=name`` with ``pin=True``
#: is that owner and nothing else: the batch is never re-sent to the quote primary or
#: to a peer, because another broker's LTP on this broker's position is a fabricated
#: number, not a degraded one. A failure leaves the rows ``priced: false`` and is
#: booked on the owner's ``portfolio`` key, never on its ``quotes`` bench.
_Books = dict[str, _Unpriced]


def _number(value: Any) -> float | None:
    """The float behind a domain ``Price``/``Quantity``/``Money`` or a raw number."""
    inner = getattr(value, "value", value)
    if isinstance(inner, bool) or inner is None:
        return None
    try:
        number = float(inner)
    except (TypeError, ValueError):
        return None
    return round(number, 2) if math.isfinite(number) else None


def _whole(value: float) -> float:
    """Quantity is a count of shares or lots; an integral one goes out as an int."""
    return int(value) if value.is_integer() else value


def _cost_basis(value: Any) -> float | None:
    """Broker cost basis, or None when the broker did not report one.

    The adapters convert a missing average into ``Decimal("0")``; a zero buy price is not a
    price, and using one reports the whole position value as unrealized profit.
    """
    number = _number(value)
    return number if number else None


def _pick(row: Mapping[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        number = _number(row.get(key))
        if number is not None:
            return number
    return None


def _funds_row(broker: str, raw: Any) -> Mapping[str, Any]:
    """The balance row inside a provider's funds payload (``data`` may be unwrapped)."""
    document = raw.get("data", raw) if isinstance(raw, Mapping) else {}
    if not isinstance(document, Mapping):
        return {}
    for segment in _FUNDS_SEGMENTS.get(broker, ()):
        block = document.get(segment)
        if isinstance(block, Mapping):
            return block
    return document


def _account(broker: str, raw: Any) -> dict[str, float | None]:
    """Available cash, margin used and equity (cash + collateral) as reported."""
    row = _funds_row(broker, raw)
    balance = _pick(row, _BALANCE_KEYS)
    margin = _pick(row, _MARGIN_KEYS)
    equity = _pick(row, _EQUITY_KEYS)
    if equity is None:
        collateral = _pick(row, _COLLATERAL_KEYS)
        equity = None if balance is None else round(balance + (collateral or 0.0), 2)
    return {"balance": balance, "margin": margin, "equity": equity}


def _read(adapter: Any, method: str) -> Any:
    """One portfolio read; a session without it is a capability failure, not a 500."""
    call = getattr(adapter, method, None)
    if not callable(call):
        raise CapabilityNotSupportedError(f"{method} is not supported by this broker")
    return call()


def _bench(runtime: BrokerRuntime, exc: BaseException) -> None:
    """Book a portfolio failure on its broker, for the window its class earns.

    :func:`tradex_market_data.feed.router._cooldown_for` answers ``None`` for an error the
    policy table does not know and ``record_failure`` wants a float, so an unmapped
    one gets the router's own default. The message is the class name only, as it is
    everywhere else on the health surface: broker text carries tokens and URLs.
    """
    seconds = _cooldown_for(exc)
    runtime.health.record_failure(
        PORTFOLIO_CAPABILITY,
        _UNKNOWN_COOLDOWN if seconds is None else seconds,
        type(exc).__name__,
    )


#: Expiry as the brokers spell it in a trading symbol: 24DEC2026.
_EXPIRY_LABEL = "%d%b%Y"


def _label(canonical: Instrument | None) -> str | None:
    """Read the derivative parts of a canonical id back out as a display label.

    ``NFO:NIFTY:20261224:24500:CE`` becomes ``NIFTY 24500 CE 24DEC2026``. This is
    needed because ``Option.symbol`` IS the underlying and no adapter fills
    ``meta.description``, so an F&O leg went out with the underlying in ``symbol``
    and nothing in ``name``: two strikes of one expiry were indistinguishable on the
    wire unless the caller parsed ``instrument``, and the app renders a label rather
    than an id. A plain equity has nothing beyond its symbol to say and stays
    ``None``; a row the registry cannot resolve has no canonical parts to read.
    """
    if canonical is None:
        return None
    parts = canonical.instrument_id
    if parts.expiry is None and parts.strike is None and parts.right is None:
        return None
    label = [parts.underlying]
    if parts.strike is not None:
        integral = parts.strike == parts.strike.to_integral_value()
        label.append(str(int(parts.strike)) if integral else str(parts.strike))
    if parts.right is not None:
        label.append(parts.right)
    if parts.expiry is not None:
        label.append(parts.expiry.strftime(_EXPIRY_LABEL).upper())
    return " ".join(part for part in label if part)


def _row(runtime: BrokerRuntime, position: Any) -> dict[str, Any] | None:
    """One holdings or position row, unpriced. Flat rows and dropped zeros included."""
    quantity = _number(getattr(position, "quantity", None))
    if not quantity:
        return None
    instrument = getattr(position, "instrument", None)
    instrument_id = getattr(instrument, "instrument_id", None)
    canonical = runtime.instrument(instrument_id) if instrument_id is not None else None
    meta = getattr(instrument, "meta", None)
    description = getattr(meta, "description", None)
    return {
        "instrument": str(canonical.instrument_id) if canonical is not None else None,
        "symbol": getattr(instrument, "symbol", None),
        "name": str(description) if description else _label(canonical),
        "quantity": _whole(quantity),
        "avg_price": _cost_basis(getattr(position, "avg_price", None)),
        "ltp": None,
        "market_value": None,
        "unrealized_pnl": None,
        "pnl_pct": None,
        "priced": False,
    }


def _price(row: dict[str, Any], ltp: float) -> None:
    """Fill the derived fields; a row never reaches the wire half-priced."""
    quantity = float(row["quantity"])
    average = row["avg_price"]
    row["ltp"] = ltp
    row["market_value"] = round(quantity * ltp, 2)
    if average is not None:
        pnl = (ltp - average) * quantity
        row["unrealized_pnl"] = round(pnl, 2)
        cost = abs(average * quantity)
        row["pnl_pct"] = round(pnl / cost * 100, 2) if cost else None
    row["priced"] = True


class PortfolioService:
    def __init__(
        self,
        config: GatewayConfig,
        runtimes: Mapping[str, BrokerRuntime],
        quotes: QuoteService,
        *,
        ttl: float = PORTFOLIO_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._runtimes = dict(runtimes)
        self._quotes = quotes
        self._ttl = ttl
        self._clock = clock
        self._cache = TTLCache(maxsize=8)
        self._flight = SingleFlight()

    def portfolio(self, broker: str | None = None) -> dict[str, Any]:
        names = self._select(broker)
        # Keyed by the normalized selection, not by what the caller typed: the raw
        # query string gave ``?broker=dhan``, ``DHAN`` and a padded one three entries
        # in a cache sized for the brokers there are, so case variation evicted them
        # against each other and defeated the one-fan-out-per-window rule.
        key = ",".join(names)
        cached = self._cache.get(key, self._clock())
        if cached is not None:
            return cached
        with self._flight.lock(key):
            cached = self._cache.get(key, self._clock())
            if cached is not None:
                return cached
            payload = self._build(names)
            self._cache.put(key, payload, self._ttl, self._clock())
            return payload

    def _select(self, broker: str | None) -> list[str]:
        """Configured broker order, external sources excluded."""
        names = [
            name
            for name in self._config.brokers
            if (runtime := self._runtimes.get(name)) is not None and not runtime.exclusive
        ]
        if broker is None:
            return names
        wanted = broker.strip().lower()
        if wanted not in names:
            # Two different facts, and this message used to call the second one the
            # first: a name that is not configured at all, versus a configured runtime
            # that holds no book because it is an external source. Same split
            # ``InstrumentDirectory.refuse_exclusive`` makes on every ``broker=``
            # surface that resolves through the directory; status and code are
            # unchanged, only the sentence the caller reads.
            runtime = self._runtimes.get(wanted)
            if runtime is not None and runtime.exclusive:
                raise BadRequest(f"{wanted} serves {SOURCE_EXCHANGE}: instruments only")
            raise BadRequest(f"unknown broker: {broker!r}")
        return [wanted]

    def _build(self, names: Iterable[str]) -> dict[str, Any]:
        pending: _Books = {}
        entries = [self._entry(name, pending) for name in names]
        self._apply_prices(pending)
        return {"ts": to_epoch_ms(datetime.now(UTC)), "brokers": entries}

    def _entry(self, name: str, pending: _Books) -> dict[str, Any]:
        runtime = self._runtimes[name]
        adapter = runtime.broker
        if adapter is None:
            # Boot failure: the class name recorded by ``build_runtimes``.
            return {"broker": name, "error": runtime.error or "BrokerUnavailableError"}
        if not runtime.health.available(PORTFOLIO_CAPABILITY):
            # A bench the last failure put here, so an auth-dead session is not
            # re-read every cache window. The entry names the recorded class: the
            # shape is the same one a fresh failure writes.
            state = runtime.health.state(PORTFOLIO_CAPABILITY)
            return {"broker": name, "error": state.last_error or "BrokerUnavailableError"}
        unpriced: _Unpriced = {}
        try:
            account = _account(name, _read(adapter, "fund_limits"))
            holdings = self._rows(runtime, _read(adapter, "get_holdings"), unpriced)
            positions = self._rows(runtime, _read(adapter, "get_positions"), unpriced)
        except _UNBENCHABLE as exc:
            # Nothing about the broker's health: this session cannot do the read.
            log.warning("portfolio read refused by %s: %s", name, type(exc).__name__)
            return {"broker": name, "error": type(exc).__name__}
        except Exception as exc:  # noqa: BLE001 - one broker outage must not sink the page
            # Class name only, as on the sibling branch above: the traceback a
            # ``log.exception`` would format carries the broker's own message,
            # which names tokens and provider URLs, onto a log surface that keeps
            # no promise of staying out of a caller's reach.
            log.warning("portfolio read failed for %s: %s", name, type(exc).__name__)
            _bench(runtime, exc)
            # The entry is an error row: a half-read book is not worth pricing.
            return {"broker": name, "error": type(exc).__name__}
        runtime.health.record_success(PORTFOLIO_CAPABILITY)
        if unpriced:
            pending[name] = unpriced
        return {
            "broker": name,
            "currency": CURRENCY,
            "account": account,
            "holdings": holdings,
            "positions": positions,
        }

    def _rows(
        self,
        runtime: BrokerRuntime,
        rows: Any,
        pending: _Unpriced,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not isinstance(rows, Iterable):
            return out
        for position in rows:
            row = _row(runtime, position)
            if row is None:
                continue
            out.append(row)
            # No adapter sets ``Position.mark_price`` (upstox and dhan both map quantity,
            # average and pnl, never a mark), so in production every row falls to the
            # ``elif`` and pays the quote batch. The branch stays: a broker that starts
            # to report its own mark is the better price and costs nothing.
            marked = _number(getattr(position, "mark_price", None))
            if marked is not None:
                _price(row, marked)
            elif row["instrument"] is not None:
                pending.setdefault(row["instrument"], []).append(row)
        return out

    def _apply_prices(self, pending: _Books) -> None:
        """Rows the broker did not mark are priced from the gateway quote.

        One batch per broker that has unpriced rows — which, since no adapter
        marks a position, is every broker with a book. The batch is pinned to that
        owner and booked on its ``portfolio`` capability: a peer's LTP would be
        another account's feed time, and benching ``quotes`` for an account poll is
        what made one rate-limited page 503 the whole quote surface. A failed batch
        leaves its rows null-priced (``priced: false``) rather than failing the page.
        """
        for name, rows_by_instrument in pending.items():
            if not rows_by_instrument:
                continue
            try:
                answers = self._quotes.quotes(
                    list(rows_by_instrument),
                    broker=name,
                    pin=True,
                    health_key=PORTFOLIO_CAPABILITY,
                )
            except Exception as exc:  # noqa: BLE001 - an unpriced row beats a failed page
                # Class name only: broker messages carry provider URLs.
                log.warning("portfolio quotes failed for %s: %s", name, type(exc).__name__)
                continue
            quotes = answers.get("quotes", {})
            for instrument, rows in rows_by_instrument.items():
                payload = quotes.get(instrument)
                ltp = payload.get("ltp") if isinstance(payload, dict) else None
                if ltp is None:
                    continue  # no price to be had: the row stays null-priced
                for row in rows:
                    _price(row, float(ltp))

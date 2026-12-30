"""Shared FastAPI dependencies for the route modules."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict
from typing import Any, cast

from fastapi import HTTPException, Request
from tradex_domain.constants import NO_SESSION_BOUND
from tradex_domain.execution import Account, AccountId, PortfolioSnapshot, Position

log = logging.getLogger(__name__)

_SERVICE_NOT_WIRED = "market data is not wired for this session"


def session_own(session: Any, name: str) -> Any:
    """An attribute the session really carries, else ``None``. Read from the
    instance dict because a mock session answers any ``getattr`` with a mock."""
    return getattr(session, "__dict__", {}).get(name)


def data_broker(session: Any) -> Any:
    """The broker market data is read from: a paper session's data broker when
    it has one, else the session broker. Orders never go through this."""
    own = session_own(session, "_data_broker") or session_own(session, "data_broker")
    return own or session.broker


def live_feed_registry(request: Request) -> Any:
    """The feed registry live quotes arrive through, or ``HTTPException(409)``."""
    from tradex_brokers import PaperBroker

    registry = getattr(request.app.state, "feed_registry", None)
    # A paper server without --data has a feed too, but no quotes ever arrive on it.
    if registry is None or isinstance(data_broker(request.app.state.session), PaperBroker):
        raise HTTPException(
            status_code=409,
            detail="this server has no live market feed; "
            "serve with --data dhan or --data upstox",
        )
    return registry


def get_session(request: Request) -> Any | None:
    """Return ``app.state.session`` for the current request.

    ``None`` when the app is bound without a TradingSession (e.g. test
    scaffolding). Route handlers that need a session should treat
    ``None`` as "no data" rather than raising.
    """
    return request.app.state.session


def require_session(status_code: int) -> Callable[[Request], Any]:
    """Dependency factory: the session, or ``HTTPException(status_code)``.

    The status differs per route family (404 reads, 400 actions) and tests pin
    it, so it is a parameter. Not for handlers that check other preconditions
    first (idempotency key, trading mode): a dependency runs before the body and
    would change which error wins.
    """

    def _dep(request: Request) -> Any:
        session = get_session(request)
        if session is None:
            raise HTTPException(status_code=status_code, detail=NO_SESSION_BOUND)
        return session

    return _dep


def _empty_portfolio() -> PortfolioSnapshot:
    """The snapshot returned when nothing can be read at all."""
    return PortfolioSnapshot(positions=[], account=None)


def _portfolio_from_cache(positions: Any, account: Any) -> PortfolioSnapshot:
    """Build a snapshot from the OMS book plus the broker account."""
    account_snapshot: Account | None
    if isinstance(account, Account):
        account_snapshot = account
    elif account is None:
        account_snapshot = None
    else:
        # A duck-typed account object (a MagicMock in the route tests, or an
        # adapter that returns its own type) is still readable through its
        # Money-typed fields. Anything unreadable degrades to "no account
        # section" rather than 500ing a position read.
        try:
            account_snapshot = Account(
                account_id=cast(AccountId, getattr(account, "account_id", None)),
                balance=getattr(account, "balance", None),
                margin=getattr(account, "margin", None),
                equity=getattr(account, "equity", None),
            )
        except Exception:
            account_snapshot = None
    try:
        position_list: list[Position] = list(positions)
    except TypeError:
        position_list = []
    return PortfolioSnapshot(positions=position_list, account=account_snapshot)


def _refresh_paper_marks(session: Any, cache: Any) -> None:
    """Mark open paper positions from the broker's real reference quote.

    Paper has no quote feed, so a filled position otherwise keeps the
    markless row ``apply_fill`` produces and reports zero unrealized P&L.
    A served paper broker carries the datalake last price as its reference;
    reading it here keeps marks current without inventing a tape. Sessions
    without a reference (tests, replays) keep their existing seeded marks.
    """
    broker = getattr(session, "broker", None)
    if getattr(broker, "reference_price", None) is None:
        return
    try:
        from tradex_brokers.paper.adapter import PaperBroker
        from tradex_execution.mark_to_market import MarkToMarketService
    except Exception:
        return
    if not isinstance(broker, PaperBroker):
        return
    try:
        positions = list(cache.all_positions())
    except Exception:
        return
    mark_service = MarkToMarketService(cache)
    for position in positions:
        quantity = getattr(getattr(position, "quantity", None), "value", None)
        if quantity is not None and quantity == 0:
            continue
        try:
            quote = broker.get_quote(position.instrument)
        except Exception:  # noqa: BLE001 - one unknown symbol must not blank the book
            log.warning(
                "paper reference mark unavailable for %s",
                getattr(getattr(position, "instrument", None), "instrument_id", "?"),
                exc_info=True,
            )
            continue
        mark_service.on_quote(quote)


def get_session_portfolio(session: Any | None) -> PortfolioSnapshot:
    """The live portfolio the portfolio routes must serve.

    **Source of truth.** The book the running session actually holds is the
    OMS cache, reached at ``session.engine.cache.all_positions()``
    (``execution/src/tradex_execution/trading_cache.py:107``). That dict is
    the one object every component that books a position writes to: the
    engine's fill path, the live fill bridge, the quote-driven
    ``MarkToMarketService`` (which re-writes each row's mark and unrealized
    P&L in place under the cache's per-instrument lock) and event-store
    recovery all write here and nowhere else. ``session.broker.get_positions()``
    is *not* that book: for paper it is the broker's own parallel dict, which
    the session's fill source never writes (``position_projection_owned is
    False`` for the paper fill path, ``execution/src/tradex_execution/fill_sources.py:206``),
    and for live it is a REST snapshot that goes stale between reads.

    This is the wiring that was missing. The routes read
    ``session.engine.cache.all_positions()`` directly, which is correct for
    the position rows but gives the caller no account section at all, so a
    UI that asked "what do I hold, and what is it worth" got the holdings
    and nothing to value them against. The session-scoped accessor this
    replaces was never consumed by anything.

    The account half comes from the broker (the only object that knows the
    balance), so one read gives the caller the book *and* the money. Both
    halves degrade independently and by intent: a broker whose account call
    raises still serves the live book, because refusing a position read over
    a funds-call failure reports a working book as empty. ``None`` session
    means no snapshot rather than an empty one, and the caller decides
    whether that is ``[]`` or an error.
    """
    if session is None:
        return _empty_portfolio()
    cache = getattr(getattr(session, "engine", None), "cache", None)
    if cache is None or not hasattr(cache, "all_positions"):
        return _empty_portfolio()
    _refresh_paper_marks(session, cache)
    try:
        positions = cache.all_positions()
    except Exception:
        return _empty_portfolio()
    broker = getattr(session, "broker", None)
    get_account = getattr(broker, "get_account", None)
    if not callable(get_account):
        return _portfolio_from_cache(positions, None)
    try:
        account = get_account()
    except Exception:
        account = None
    return _portfolio_from_cache(positions, account)


__all__ = ["get_session", "get_session_portfolio", "require_session"]


def runtime_caps(runtime: Any) -> Any:
    """A broker runtime's capability table as plain JSON values."""
    capabilities = runtime.capabilities
    if capabilities is None:
        return None
    if isinstance(capabilities, (list, tuple)):
        return list(capabilities)
    try:
        data = asdict(capabilities)
    except TypeError:
        return {
            key: getattr(capabilities, key)
            for key in dir(capabilities) if not key.startswith("_")
            and not callable(getattr(capabilities, key, None))
        }
    return {k: list(v) if isinstance(v, tuple) else v for k, v in data.items()}


def service(request: Request, name: str) -> Any:
    service = getattr(request.app.state, name, None)
    if service is None:
        raise HTTPException(status_code=503, detail=_SERVICE_NOT_WIRED)
    return service


async def run_sync(
    request: Request, fn: Any, *args: Any, history: bool = False, **kwargs: Any
) -> Any:
    runner = (
        getattr(request.app.state, "run_history", None)
        if history
        else getattr(request.app.state, "run", None)
    )
    if runner is None and history:
        runner = getattr(request.app.state, "run", None)
    if callable(runner):
        return await runner(fn, *args, **kwargs)
    return await asyncio.to_thread(fn, *args, **kwargs)


def history_service(request: Request, session: Any | None) -> Any:
    svc = getattr(request.app.state, "history", None)
    if svc is not None:
        return svc
    graph = session_own(session, "market_graph") if session is not None else None
    if graph is not None and getattr(graph, "history", None) is not None:
        return graph.history
    raise HTTPException(status_code=503, detail=_SERVICE_NOT_WIRED)

"""Lane 3i — the portfolio routes must serve the live session book.

The single observed fact that put this lane on the programme: the routes
served a book the running session never wrote. ``/positions`` read
``session.engine.cache.all_positions()`` (the right object) but with no
account half, and ``/holdings`` read ``session.broker.get_holdings()`` — for
a paper session that is the broker's *own* position dict, which the session's
fill path never writes: ``PaperFillSource.position_projection_owned is False``
(``execution/src/tradex_execution/fill_sources.py:206``), so the engine books
the OMS cache and the broker's dict stays empty. A session holding a filled
position reported a flat account on ``/holdings``. That is the stub.

The live source of truth is the OMS cache reached at
``session.engine.cache.all_positions()``
(``execution/src/tradex_execution/trading_cache.py:107``), exposed here through
``get_session_portfolio`` in ``interfaces/src/tradex_interfaces/routes/deps.py``.

The tests below are built on a *real* boot (``TradingSession.paper``), not a
mocked session, because the point is exactly that the route reaches the object
the engine wrote to. Negative controls mutate the live object in place and
assert the route output moves — a route returning a constant or a stub cannot
pass them.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from starlette.testclient import TestClient
from tradex_config.schema import AppConfig, RiskConfig
from tradex_domain import UNBOUNDED
from tradex_domain.enums import OrderSide
from tradex_domain.execution import Position
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Price, Quantity
from tradex_interfaces.fastapi_app import create_app
from tradex_runtime.session import TradingSession
from trading.tests.risk_support import publish_fresh_quote

_INSTRUMENT = Equity.of("NSE", "RELIANCE")

#: A complete, deliberately huge risk policy. The two P&L guards opt out with
#: ``UNBOUNDED`` — the documented opt-out, not an omission — because a test
#: session has no quote-driven mark service and the guards fail closed without
#: one, which is not what these tests are about.
def _risk() -> RiskConfig:
    return RiskConfig(
        max_order_value=Decimal("10000000"),
        max_position_value=Decimal("10000000"),
        max_orders_per_minute=1000,
        max_daily_loss_amt=UNBOUNDED,
        max_drawdown_pct=UNBOUNDED,
        reject_unknown_market_value=False,
        require_fresh_marks=False,
        cash_provider=lambda: Decimal("1000000"),
    )


@pytest.fixture
def session(tmp_path) -> TradingSession:
    """A real booted paper session, stopped by the fixture.

    Isolated runtime_dir (INT wave-1 merge fix): journal-always boot shares
    the default runtime journal, whose accumulated fills refuse a fresh
    cash anchor — each test gets its own journal.
    """
    session = TradingSession.paper(
        config=AppConfig(mode="paper", risk=_risk(), runtime_dir=str(tmp_path))
    )
    session.start()
    yield session  # type: ignore[misc]
    session.stop()


@pytest.fixture
def client(session: TradingSession) -> TestClient:
    """The app bound to the live session (no API key — the paper posture)."""
    return TestClient(create_app(session=session))


class _OneBuyStrategy:
    """Emit exactly one BUY of a stated quantity on its first bar."""

    strategy_id = "portfolio-live-state-buy"
    version = "1.0.0"

    def __init__(self, qty: Decimal) -> None:
        self._qty = qty
        self._done = False
        self.signals: list = []

    def on_bar(self, context, candle):
        if self._done:
            return None
        self._done = True
        from tradex_domain.strategy import Signal

        signal = Signal(
            instrument=candle.instrument,
            direction=OrderSide.BUY,
            strength=1.0,
            reason="portfolio-live-state test buy",
            quantity=Quantity(value=self._qty),
            timestamp=candle.timestamp,
        )
        self.signals.append(signal)
        return signal

    def on_quote(self, context, quote) -> None:
        pass

    def on_fill(self, context, fill) -> None:
        pass


def _bar(price: str, ts: datetime):
    from tradex_domain import OHLC, Candle, Timeframe

    p = Price(value=Decimal(price))
    return Candle(
        instrument=_INSTRUMENT,
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(value=Decimal("1000")),
        timestamp=ts,
    )


def _buy_market(session: TradingSession, qty: Decimal) -> None:
    """Buy *qty* through the real paper bar path (wave-3 ruling).

    Paper fills now use the backtest fill model (``SimulatedFillSource``),
    which fills a priced order: a bare MARKET submit has no price to fill
    at and is rejected. The production door is bus Candle → strategy
    engine (``next_open``: signal on bar N fills at bar N+1's open) →
    ``engine.submit`` with the reference price stamped. Drive that —
    register a one-shot BUY strategy on the session's strategy engine and
    publish two bars at 100.25 — so the fill the assertions read is a real
    fill, with the same quantity and price the old quote-seeded submit
    produced.
    """
    strategy_engine = session.strategy_engine
    assert strategy_engine is not None
    strategy_engine.register(_OneBuyStrategy(qty))
    t0 = datetime(2026, 8, 3, 10, 30, tzinfo=UTC)
    publish_fresh_quote(session, _INSTRUMENT, "100.25")
    session.bus.publish(_bar("100.25", t0))
    session.bus.publish(
        _bar("100.25", datetime(2026, 8, 3, 10, 31, tzinfo=UTC))
    )


# ---------------------------------------------------------------------------
# The route reaches the live book
# ---------------------------------------------------------------------------


def _positions(client: TestClient) -> list:
    return client.get("/api/portfolio").json()["positions"]


def test_positions_reflects_a_real_fill(session: TradingSession, client: TestClient):
    """A fill that lands in the live book is what ``/api/portfolio`` returns."""
    assert _positions(client) == []
    _buy_market(session, Decimal("10"))

    body = _positions(client)
    assert len(body) == 1
    assert body[0]["instrument"] == "NSE:RELIANCE"
    assert body[0]["quantity"] == 10
    # The canonical economic projection is what the parity suite pins, and the
    # route must not drift from it.
    assert body[0]["avg_price"] == 100.25




# ---------------------------------------------------------------------------
# Negative controls — mutate the live object, assert the route output moves
# ---------------------------------------------------------------------------


def test_positions_moves_when_the_live_book_moves(session: TradingSession, client: TestClient):
    """Control: the route reads the live object, not a constant.

    Writes a distinct position directly into the OMS cache the engine uses and
    asserts the route's response changes with it. A route serving a stub or a
    hardcoded list cannot pass, and neither can one that reads the broker's
    own dict (which this write does not touch).
    """
    before = _positions(client)
    assert before == []

    live = session.engine.cache
    marker = Position(
        instrument=_INSTRUMENT,
        quantity=Quantity(value=Decimal("17")),
        avg_price=Price(value=Decimal("250.5")),
        realized_pnl=_money(Decimal("3")),
        unrealized_pnl=_money(Decimal("4")),
    )
    live.update_position(marker)

    after = _positions(client)
    assert len(after) == 1
    assert after[0]["instrument"] == "NSE:RELIANCE"
    assert after[0]["quantity"] == 17
    # The marker's economic values come back through the canonical projection,
    # so this also proves the projection is fed the live rows and not a copy
    # captured at boot.
    assert after[0]["avg_price"] == 250.5
    assert after[0]["realized_pnl"] == 3
    assert after[0]["unrealized_pnl"] == 4






# ---------------------------------------------------------------------------
# The accessor is the single source the routes read
# ---------------------------------------------------------------------------


def test_the_accessor_reads_the_oms_book_and_the_account(session: TradingSession):
    """``get_session_portfolio`` is the live object, not a reconstruction."""
    from tradex_interfaces.routes.deps import get_session_portfolio

    assert get_session_portfolio(None).positions == []

    _buy_market(session, Decimal("10"))
    snapshot = get_session_portfolio(session)

    (position,) = snapshot.positions
    assert str(position.instrument.instrument_id) == "NSE:RELIANCE"
    assert position.quantity.value == Decimal("10")
    # The account half is the broker's, and it is the same Money the
    # ``/account`` route already serves — one read, book and money.
    assert snapshot.account is not None
    assert snapshot.account.balance is not None
    assert snapshot.account.balance.amount == Decimal("100000")


def test_a_broker_that_cannot_read_its_account_still_serves_the_book(
    session: TradingSession, client: TestClient
):
    """A funds-call failure must not turn a working book into an empty one.

    The money really is unknown, so ``/api/portfolio`` reports the account
    as null rather than fabricate a zero. The book shares none of that
    dependency and is still served.
    """
    _buy_market(session, Decimal("10"))

    def _boom() -> None:
        raise RuntimeError("funds endpoint down")

    session.broker.get_account = _boom  # type: ignore[method-assign]

    payload = client.get("/api/portfolio").json()
    assert payload["account"] is None
    body = payload["positions"]
    assert [row["instrument"] for row in body] == ["NSE:RELIANCE"]
    assert body[0]["quantity"] == 10

    # The book is still served when the account is unreadable, and the
    # account half of the snapshot is dropped rather than reported as zero.
    from tradex_interfaces.routes.deps import get_session_portfolio

    snapshot = get_session_portfolio(session)
    assert snapshot.account is None
    assert [str(p.instrument.instrument_id) for p in snapshot.positions] == ["NSE:RELIANCE"]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _money(amount: Decimal):
    from tradex_domain.value_objects import Money

    return Money(amount=amount, currency="INR")

"""Task 13 (A): sync lake/broker work must not run on the event loop.

Behavioural heartbeat proofs mirroring
``interfaces/tests/test_chart_backtest_off_loop.py``: a fake parquet/broker
call parks on a ``threading.Event`` that only a heartbeat task on the *same*
loop can release. If the handler runs the sync call inline, the loop is
wedged, the heartbeat never ticks, the fake times out on its own thread
clock, and the recorded tick delta is zero. If the handler offloads with
``asyncio.to_thread`` the heartbeat ticks while the fake is parked.
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

from tradex_config.schema import AppConfig, RiskConfig  # noqa: E402
from tradex_domain import UNBOUNDED  # noqa: E402
from tradex_domain.execution import Position  # noqa: E402
from tradex_domain.instruments import Equity  # noqa: E402
from tradex_domain.value_objects import Money, Price, Quantity  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.routes import stream_indicators as si  # noqa: E402
from tradex_runtime.session_impl import TradingSession  # noqa: E402

_BUDGET = 5.0


@pytest.fixture(autouse=True)
def _hermetic_workspace_db(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADEX_WORKSPACE_DB", str(tmp_path / "workspace.sqlite"))


class _Heartbeat:
    def __init__(self) -> None:
        self.ticks = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.observed: list[int] = []

    async def run(self) -> None:
        while not self.entered.is_set():
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.ticks += 1
        self.release.set()

    def park(self) -> None:
        before = self.ticks
        self.entered.set()
        self.release.wait(_BUDGET)
        self.observed.append(self.ticks - before)


async def _get(app, path: str, **kwargs):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.get(path, **kwargs)



def _paper_session(tmp_path) -> TradingSession:
    return TradingSession.paper(
        config=AppConfig(
            mode="paper",
            runtime_dir=str(tmp_path),
            risk=RiskConfig(
                max_order_value=UNBOUNDED,
                max_position_value=UNBOUNDED,
                max_orders_per_minute=1000,
                max_daily_loss_amt=UNBOUNDED,
                max_drawdown_pct=UNBOUNDED,
            ),
        )
    )


def test_broker_account_call_leaves_event_loop_free() -> None:
    beat = _Heartbeat()

    class _FakeBroker:
        def get_account(self):
            beat.park()
            money = SimpleNamespace(amount=100, currency="INR")
            return SimpleNamespace(balance=money, margin=money, equity=money)

    session = SimpleNamespace(broker=_FakeBroker())

    async def scenario():
        task = asyncio.create_task(beat.run())
        try:
            return await _get(create_app(session=session), "/api/portfolio")
        finally:
            await task

    response = asyncio.run(scenario())

    assert beat.observed, "broker.get_account was never called"
    assert beat.observed[0] > 0, (
        "GET /api/portfolio ran the sync broker REST call on the event loop"
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("path", ["/api/portfolio", "/api/portfolio/export.csv"])
def test_paper_position_marks_leave_event_loop_free(tmp_path, path) -> None:
    """Pricing an open paper position is a broker REST call when served."""
    session = _paper_session(tmp_path)
    try:
        session.engine.cache.set_position(
            Position(
                instrument=Equity.of("NSE", "RELIANCE"),
                quantity=Quantity(value=Decimal("1")),
                avg_price=Price(value=Decimal("100")),
                realized_pnl=Money(amount=Decimal("0"), currency="INR"),
                unrealized_pnl=Money(amount=Decimal("0"), currency="INR"),
            )
        )

        beat = _Heartbeat()

        def _slow_reference(_inst):
            beat.park()
            return Decimal("101"), datetime.now(UTC)

        session.broker.reference_price = _slow_reference

        async def scenario():
            task = asyncio.create_task(beat.run())
            try:
                return await _get(create_app(session=session), path)
            finally:
                beat.entered.set()
                await task

        response = asyncio.run(scenario())
    finally:
        session.stop()

    assert beat.observed, "the position was never priced"
    assert beat.observed[0] > 0, f"GET {path} priced a position on the event loop"
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("path", "legs"),
    [
        ("/api/orders", {}),
        ("/api/orders/bracket", {"stop_loss_price": "95", "target_price": "110"}),
    ],
)
def test_paper_order_pricing_leaves_event_loop_free(tmp_path, path, legs) -> None:
    """Pricing a manual paper order is a broker REST call when served."""
    session = _paper_session(tmp_path)
    submitted = []
    submit = session.engine.submit

    def _record(order_request, *args, **kwargs):
        submitted.append(order_request)
        return submit(order_request, *args, **kwargs)

    try:
        beat = _Heartbeat()

        def _slow_reference(_inst):
            beat.park()
            return Decimal("101"), datetime.now(UTC)

        session.broker.reference_price = _slow_reference
        session.engine.submit = _record
        # The paper account refuses brackets; only the pricing before that is under test.
        session.broker._capabilities = SimpleNamespace(supports_super_order=True)

        async def scenario():
            transport = httpx.ASGITransport(app=create_app(session=session))
            task = asyncio.create_task(beat.run())
            try:
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://testserver"
                ) as client:
                    return await client.post(
                        path,
                        json={
                            "exchange": "NSE",
                            "symbol": "RELIANCE",
                            "side": "BUY",
                            "quantity": "1",
                            "order_type": "LIMIT",
                            "price": "105",
                            **legs,
                        },
                        headers={"Idempotency-Key": "t13-order"},
                    )
            finally:
                beat.entered.set()
                await task

        response = asyncio.run(scenario())
    finally:
        session.stop()

    assert beat.observed, f"the order was never priced: {response.text}"
    assert all(beat.observed), f"POST {path} priced the order on the event loop"
    assert [r.price.value for r in submitted] == [Decimal("101")], response.text


def test_ensure_loaded_does_not_wait_for_slow_lake_read(monkeypatch) -> None:
    """The push path must not join the tail-load thread on the loop."""
    def _slow_load(*_a):
        time.sleep(0.4)
        return [
            {"time": 1, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}
        ]

    monkeypatch.setattr(si, "_load_datalake_tail", _slow_load)
    tails = si.IndicatorTailCache()
    started = time.monotonic()
    tail = tails.ensure_loaded(("NSE:T13", "1m"), 1788267000)
    elapsed = time.monotonic() - started
    assert elapsed < 0.2, f"ensure_loaded blocked the caller for {elapsed:.2f}s"
    assert tail.bars == [], "cold load must degrade to empty tail, not block"
    # The abandoned load still publishes asynchronously for the next push.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and tails.stats()["loads"] < 1:
        time.sleep(0.01)
    assert tails.stats()["loads"] == 1


@pytest.mark.parametrize(
    ("engine_method", "method", "path", "body"),
    [
        (
            "submit",
            "POST",
            "/api/orders",
            {
                "exchange": "NSE", "symbol": "RELIANCE", "side": "BUY",
                "quantity": "1", "order_type": "LIMIT", "price": "105",
            },
        ),
        ("cancel", "DELETE", "/api/orders/no-such-order", None),
        ("trip", "POST", "/api/safety/kill-switch", {"action": "trip", "reason": "t"}),
    ],
)
def test_engine_venue_calls_leave_event_loop_free(
    tmp_path, engine_method, method, path, body
) -> None:
    """Submit, cancel and a kill-switch trip reach the venue: never on the loop."""
    session = _paper_session(tmp_path)
    try:
        beat = _Heartbeat()
        real = getattr(session.engine, engine_method)

        def _slow(*args, **kwargs):
            beat.park()
            return real(*args, **kwargs)

        setattr(session.engine, engine_method, _slow)
        session.broker.reference_price = lambda _inst: (Decimal("101"), datetime.now(UTC))

        async def scenario():
            transport = httpx.ASGITransport(app=create_app(session=session))
            task = asyncio.create_task(beat.run())
            try:
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://testserver"
                ) as client:
                    return await client.request(
                        method, path, json=body, headers={"Idempotency-Key": "t13-venue"}
                    )
            finally:
                beat.entered.set()
                await task

        response = asyncio.run(scenario())
    finally:
        session.stop()

    assert beat.observed, f"engine.{engine_method} was never called: {response.text}"
    assert beat.observed[0] > 0, f"{method} {path} ran engine.{engine_method} on the event loop"

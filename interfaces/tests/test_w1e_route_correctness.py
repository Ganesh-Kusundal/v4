"""W1E route correctness (wave 1): T10 safety routes, T11 fail-closed HTTP
gates, T12 simulator validation, T13 lake failures are not HTTP 200, T14 one
order-status vocabulary.

The engine side (``orders_allowed`` / ``trip`` / ``reset`` / ``arm_live`` /
``disarm_live``) is W1A's; these tests drive the routes against a fake engine
implementing that brief's signatures.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_env_file(tmp_path, monkeypatch):
    monkeypatch.setattr("tradex_interfaces.lake.gap_sync.ENV_FILE", tmp_path / "absent.env")


# --------------------------------------------------------------------------
# Fakes implementing the W1A brief engine interface
# --------------------------------------------------------------------------


class _FakeEngine:
    """W1A brief surface: orders_allowed(), trip/reset/arm_live/disarm_live."""

    def __init__(self, *, allowed: bool = True, raise_on_gate: bool = False) -> None:
        self._allowed = allowed
        self._raise_on_gate = raise_on_gate
        self._tripped = False
        self._reason = ""
        self.live_orders_armed = False
        self.calls: list[tuple[str, str]] = []
        self.submitted: list = []
        self._orders: dict[str, object] = {}

    # W1A gate
    def orders_allowed(self):
        if self._raise_on_gate:
            raise RuntimeError("gate unavailable")
        if self._tripped:
            return SimpleNamespace(allowed=False, reason="kill_switch_active")
        if not self._allowed:
            return SimpleNamespace(allowed=False, reason="live_orders_disarmed")
        return SimpleNamespace(allowed=True, reason=None)

    @property
    def kill_switch(self) -> bool:
        return self._tripped

    @property
    def kill_switch_reason(self) -> str:
        return self._reason

    # W1A commands
    def trip(self, reason: str = "") -> None:
        self.calls.append(("trip", reason))
        self._tripped = True
        self._reason = reason

    def reset(self) -> None:
        self.calls.append(("reset", ""))
        self._tripped = False
        self._reason = ""

    def arm_live(self) -> None:
        self.calls.append(("arm_live", ""))
        self.live_orders_armed = True

    def disarm_live(self) -> None:
        self.calls.append(("disarm_live", ""))
        self.live_orders_armed = False

    # order plumbing for T11/T14 route tests
    def submit(self, request):
        self.submitted.append(request)
        from tradex_domain.enums import OrderStatus
        from tradex_domain.execution import OrderReceipt
        from tradex_domain.value_objects import OrderId

        return OrderReceipt(
            order_id=OrderId(value="o-1"),
            status=OrderStatus.SUBMITTED,
            message="submitted",
        )

    def all_orders(self):
        return list(self._orders.values())

    def get_order(self, order_id):
        return self._orders.get(str(getattr(order_id, "value", order_id)))

    def cancel(self, order_id, correlation_id=None):
        from dataclasses import replace

        order = self._orders[str(getattr(order_id, "value", order_id))]
        from tradex_domain.enums import OrderStatus

        return replace(order, status=OrderStatus.CANCELLED)  # type: ignore[arg-type]


class _FakeSession:
    def __init__(self, engine: _FakeEngine | None = None, *, mode: str = "live") -> None:
        self.engine = engine or _FakeEngine()
        self.mode = mode
        self.state = "READY"
        self._live_orders_enabled = True
        self.broker = SimpleNamespace(
            capabilities=SimpleNamespace(supports_super_order=True)
        )


def _safety_client(session) -> TestClient:
    from tradex_interfaces.routes.safety import router

    app = FastAPI()
    app.state.session = session
    app.include_router(router)
    return TestClient(app)


def _orders_client(session) -> TestClient:
    """Orders router on a bare app.

    Deliberately not ``create_app``: building the full app with a bound
    session imports the runtime feed stack (and, transitively, the broker
    packages), which these route-gate tests do not need.
    """
    from tradex_interfaces.routes.orders import create_orders_router

    app = FastAPI()
    app.state.session = session
    app.include_router(create_orders_router())
    return TestClient(app)


def _order(order_id: str, status_name: str):
    from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
    from tradex_domain.execution import Order
    from tradex_domain.instruments import Equity
    from tradex_domain.value_objects import OrderId, Price, Quantity

    return Order(
        order_id=OrderId(value=order_id),
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("1")),
        price=Price(value=Decimal("100")),
        time_in_force=TimeInForce.DAY,
        status=OrderStatus[status_name],
    )


# --------------------------------------------------------------------------
# T10 — safety routes (one test per command)
# --------------------------------------------------------------------------


def test_safety_trip_calls_engine_trip():
    session = _FakeSession()
    resp = _safety_client(session).post(
        "/api/safety/kill-switch", json={"action": "trip", "reason": "manual"}
    )
    assert resp.status_code == 200, resp.text
    assert ("trip", "manual") in session.engine.calls
    body = resp.json()
    assert body["kill_switch_active"] is True
    assert body["kill_switch_reason"] == "manual"


def test_safety_reset_calls_engine_reset():
    session = _FakeSession()
    session.engine.trip("earlier")
    resp = _safety_client(session).post("/api/safety/kill-switch", json={"action": "reset"})
    assert resp.status_code == 200, resp.text
    assert ("reset", "") in session.engine.calls
    assert resp.json()["kill_switch_active"] is False


def test_safety_arm_calls_engine_arm_live():
    session = _FakeSession()
    resp = _safety_client(session).post("/api/safety/live-orders", json={"action": "arm"})
    assert resp.status_code == 200, resp.text
    assert ("arm_live", "") in session.engine.calls
    assert resp.json()["live_orders_armed"] is True


def test_safety_disarm_calls_engine_disarm_live():
    session = _FakeSession()
    session.engine.arm_live()
    resp = _safety_client(session).post(
        "/api/safety/live-orders", json={"action": "disarm"}
    )
    assert resp.status_code == 200, resp.text
    assert ("disarm_live", "") in session.engine.calls
    assert resp.json()["live_orders_armed"] is False


def test_safety_status_reports_engine_state():
    session = _FakeSession()
    session.engine.trip("risk")
    resp = _safety_client(session).get("/api/safety")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kill_switch_active"] is True
    assert body["kill_switch_reason"] == "risk"
    assert body["orders_allowed"] is False
    assert body["orders_allowed_reason"] == "kill_switch_active"


def test_safety_routes_require_a_session():
    app = FastAPI()
    app.state.session = None
    from tradex_interfaces.routes.safety import router

    app.include_router(router)
    client = TestClient(app)
    assert client.post("/api/safety/kill-switch", json={"action": "trip"}).status_code == 503
    assert client.get("/api/safety").status_code == 503


def test_safety_unknown_action_is_422():
    resp = _safety_client(_FakeSession()).post(
        "/api/safety/kill-switch", json={"action": "explode"}
    )
    assert resp.status_code == 422


# --------------------------------------------------------------------------
# T11 — HTTP gates fail closed on engine.orders_allowed()
# --------------------------------------------------------------------------


def test_route_denies_when_engine_denies():
    session = _FakeSession(_FakeEngine(allowed=False))
    client = _orders_client(session)
    resp = client.post(
        "/api/orders",
        json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
        headers={"Idempotency-Key": "w1e-deny-1"},
    )
    assert resp.status_code == 503, resp.text
    assert session.engine.submitted == []


def test_bracket_route_denies_when_engine_denies():
    session = _FakeSession(_FakeEngine(allowed=False))
    client = _orders_client(session)
    resp = client.post(
        "/api/orders/bracket",
        json={
            "instrument_id": "NSE:RELIANCE",
            "side": "BUY",
            "order_type": "LIMIT",
            "quantity": 1,
            "price": "100",
            "stop_loss_price": "90",
            "target_price": "110",
        },
        headers={"Idempotency-Key": "w1e-deny-bracket"},
    )
    assert resp.status_code == 503, resp.text
    assert session.engine.submitted == []


def test_route_denies_when_engine_gate_raises():
    """Fail closed: a gate that cannot answer is a denial, not a pass."""
    session = _FakeSession(_FakeEngine(raise_on_gate=True))
    client = _orders_client(session)
    resp = client.post(
        "/api/orders",
        json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
        headers={"Idempotency-Key": "w1e-deny-raises"},
    )
    assert resp.status_code == 503, resp.text
    assert session.engine.submitted == []


def test_feed_status_payload_denies_when_engine_denies():
    from tradex_interfaces._helpers import feed_status_payload

    payload = feed_status_payload(_FakeSession(_FakeEngine(allowed=False)))
    assert payload["live_orders_enabled"] is False


def test_feed_status_payload_allows_when_engine_allows():
    from tradex_interfaces._helpers import feed_status_payload

    payload = feed_status_payload(_FakeSession(_FakeEngine(allowed=True)))
    assert payload["live_orders_enabled"] is True


# --------------------------------------------------------------------------
# T12 — simulator rejects unknown symbol/strategy (no silent substitution)
# --------------------------------------------------------------------------


def test_simulator_rejects_unknown_symbol_and_strategy():
    from tradex_interfaces.lake.simulator import (
        SimulateValidationError,
        sanitize_simulate_params,
    )

    with pytest.raises(SimulateValidationError):
        sanitize_simulate_params({"symbol": "BAD SYMBOL!", "strategy": "sma_crossover"})
    with pytest.raises(SimulateValidationError):
        sanitize_simulate_params({"symbol": "RELIANCE.NS", "strategy": "bogus"})
    # defaults for omitted fields are unchanged
    assert sanitize_simulate_params({})["strategy"] == "sma_crossover"
    assert sanitize_simulate_params({})["symbol"] == "RELIANCE.NS"


def test_simulator_route_unknown_symbol_and_strategy_are_400():
    from tradex_interfaces.fastapi_app import create_app

    client = TestClient(create_app(session=None))
    bad_symbol = client.post("/api/lake/simulate", json={"symbol": "BAD SYMBOL!"})
    assert bad_symbol.status_code == 400, bad_symbol.text
    bad_strategy = client.post(
        "/api/lake/simulate",
        json={"symbol": "RELIANCE.NS", "strategy": "bogus"},
    )
    assert bad_strategy.status_code == 400, bad_strategy.text


# --------------------------------------------------------------------------
# T13 — lake failures are not HTTP 200 (one test per failure class)
# --------------------------------------------------------------------------


class _FakeCatalog:
    def close(self) -> None:
        pass


class _FakeService:
    def __init__(self, error: Exception | None = None) -> None:
        self._error = error

    def execute(
        self,
        sql: str,
        limit: int = 100,
        *,
        require_complete: bool = False,
        include_fingerprint: bool = True,
    ):
        if self._error is not None:
            raise self._error
        raise AssertionError("no result configured")


@pytest.fixture()
def _patch_query_service(monkeypatch):
    def _install(error: Exception | None) -> None:
        monkeypatch.setattr(
            "tradex_interfaces.lake.store.make_query_service",
            lambda *args, **kwargs: (_FakeCatalog(), _FakeService(error=error)),
        )

    return _install


def test_lake_sql_required_is_not_200(_patch_query_service):
    from tradex_interfaces.fastapi_app import create_app

    _patch_query_service(None)
    resp = TestClient(create_app(session=None)).post(
        "/api/lake/query", json={"sql": "  ", "limit": 5}
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["ok"] is False
    assert resp.json()["error"] == "sql_required"


def test_lake_query_not_allowed_is_not_200(_patch_query_service):
    from duck_analytics.query import QueryNotAllowedError
    from tradex_interfaces.fastapi_app import create_app

    _patch_query_service(QueryNotAllowedError("DROP TABLE is not allowed"))
    resp = TestClient(create_app(session=None)).post(
        "/api/lake/query", json={"sql": "DROP TABLE ohlcv", "limit": 5}
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "query_not_allowed"


def test_lake_query_with_a_sql_mistake_is_the_callers_error(_patch_query_service):
    import duckdb
    from tradex_interfaces.fastapi_app import create_app

    _patch_query_service(duckdb.BinderException('Referenced column "nope" not found'))
    resp = TestClient(create_app(session=None)).post(
        "/api/lake/query", json={"sql": "SELECT nope FROM ohlcv", "limit": 5}
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "invalid_sql"
    assert "nope" in resp.json()["detail"]


def test_lake_query_failed_is_not_200(_patch_query_service):
    from tradex_interfaces.fastapi_app import create_app

    _patch_query_service(RuntimeError("boom"))
    resp = TestClient(create_app(session=None)).post(
        "/api/lake/query", json={"sql": "SELECT 1", "limit": 5}
    )
    assert resp.status_code == 500, resp.text
    assert resp.json()["error"] == "query_failed"


def test_lake_empty_datalake_is_not_200(tmp_path, monkeypatch):
    from tradex_interfaces.fastapi_app import create_app

    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))
    resp = TestClient(create_app(session=None)).post(
        "/api/lake/breadth", json={"dma": 50, "days": 10}
    )
    assert resp.status_code == 404, resp.text
    assert resp.json()["ok"] is False
    assert resp.json()["error"] == "empty_datalake"


def test_lake_invalid_rank_by_is_not_200():
    from tradex_interfaces.fastapi_app import create_app

    resp = TestClient(create_app(session=None)).post(
        "/api/lake/intraday-screener/run", json={"rank_by": "bogus"}
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "invalid_rank_by"


def test_lake_look_ahead_is_not_200():
    from tradex_interfaces.fastapi_app import create_app

    resp = TestClient(create_app(session=None)).post(
        "/api/lake/intraday-screener/backtest",
        json={"scan_time": "09:45", "entry_time": "09:45", "exit_time": "15:15"},
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "look_ahead_bias"


def test_lake_broker_unavailable_is_not_200(monkeypatch):
    from tradex_interfaces.fastapi_app import create_app

    monkeypatch.setattr(
        "tradex_interfaces.lake.gap_sync.run_gap_sync",
        lambda args: {
            "ok": False,
            "error": "broker_unavailable",
            "detail": "dhan: down",
            "synced_symbols": 0,
        },
    )
    resp = TestClient(create_app(session=None)).post(
        "/api/lake/gap-sync", json={"dry_run": True}
    )
    assert resp.status_code == 503, resp.text
    assert resp.json()["error"] == "broker_unavailable"


def test_lake_sync_locked_is_not_200(monkeypatch):
    from tradex_interfaces.fastapi_app import create_app

    monkeypatch.setattr(
        "tradex_interfaces.lake.gap_sync.run_gap_sync",
        lambda args: {"ok": False, "error": "sync_locked", "detail": "held"},
    )
    resp = TestClient(create_app(session=None)).post(
        "/api/lake/gap-sync", json={"dry_run": True}
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "sync_locked"


def test_gap_sync_refuses_while_another_sync_runs(tmp_path, monkeypatch):
    from tradex_interfaces.fastapi_app import create_app
    from tradex_interfaces.lake import gap_sync
    from tradex_market_data.sync_service import SyncReport, SyncService, sync_lock

    calls = []
    gap_sync.reset_gap_sync_job_for_tests()
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))
    (tmp_path / "ohlcv" / "symbol=RELIANCE").mkdir(parents=True)
    monkeypatch.setattr("tradex_config.env.load_env_file", lambda *a, **k: ())
    monkeypatch.setattr(
        "tradex_interfaces.lake.gap_sync.build_broker_from_env",
        lambda name: SimpleNamespace(connect=lambda: None),
    )
    monkeypatch.setattr(
        "tradex_market_data.symbol_resolve.resolve_universe_symbols",
        lambda broker, insts: SimpleNamespace(ok=insts, quarantine=[], renamed=[]),
    )
    # A report a real route can serialise, so an unlocked run fails on the assert.
    monkeypatch.setattr(
        SyncService,
        "converge",
        lambda self, instruments, start, end, **k: (
            calls.append(instruments)
            or SyncReport(requested=1, fetched=0, written=0, converged=True)
        ),
    )

    with sync_lock(tmp_path):
        resp = TestClient(create_app(session=None)).post(
            "/api/lake/gap-sync", json={"wait": True}
        )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"] == "sync_locked"
    assert calls == []


def test_lake_simulator_unavailable_is_not_200(tmp_path, monkeypatch):
    from tradex_interfaces.fastapi_app import create_app

    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))
    resp = TestClient(create_app(session=None)).post(
        "/api/lake/simulate", json={"symbol": "NOPE.NS", "strategy": "sma_crossover"}
    )
    assert resp.status_code == 404, resp.text
    assert resp.json()["ok"] is False
    assert resp.json()["error"] == "lake_unavailable"


# --------------------------------------------------------------------------
# T14 — one order-status vocabulary across order routes
# --------------------------------------------------------------------------


def test_order_status_is_one_vocabulary():
    from tradex_interfaces.routes.chart import chart_order_status

    engine = _FakeEngine()
    engine._orders["o-ack"] = _order("o-ack", "ACK")
    session = _FakeSession(engine, mode="paper")
    client = _orders_client(session)

    placed = client.post(
        "/api/orders",
        json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
        headers={"Idempotency-Key": "w1e-vocab-1"},
    )
    assert placed.status_code == 200, placed.text
    assert placed.json()["status"] == chart_order_status("SUBMITTED")

    listed = client.get("/api/orders")
    assert listed.status_code == 200, listed.text
    rows = {r["order_id"]: r["status"] for r in listed.json()}
    assert rows["o-ack"] == chart_order_status("ACK")

    fetched = client.get("/api/orders/o-ack")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["status"] == chart_order_status("ACK")

    cancelled = client.delete(
        "/api/orders/o-ack", headers={"Idempotency-Key": "w1e-vocab-cancel"}
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == chart_order_status("CANCELLED")

    for value in (
        placed.json()["status"],
        rows["o-ack"],
        fetched.json()["status"],
        cancelled.json()["status"],
    ):
        assert value == value.lower()
        assert value in {
            "pending",
            "working",
            "partial",
            "filled",
            "cancelled",
            "rejected",
            "unknown",
        }


# --------------------------------------------------------------------------
# W1 close: fail-closed missing gate, paper denial, real-engine safety flow
# --------------------------------------------------------------------------


def _real_engine(_tmp_path=None):
    from tradex_execution.engine import ExecutionEngine
    from tradex_execution.fill_sources import SimulatedFillSource
    from tradex_execution.recovery import InMemoryEventStore
    from tradex_reactive.bus import ReactiveBus

    return ExecutionEngine(
        ReactiveBus(), SimulatedFillSource(), event_store=InMemoryEventStore()
    )


def test_missing_engine_gate_denies_orders():
    """A session whose engine has no orders_allowed() is a denial, not a pass."""
    from tradex_interfaces._helpers import engine_order_gate

    engine = _FakeEngine()
    engine.orders_allowed = None  # type: ignore[assignment]
    session = _FakeSession(engine)
    assert engine_order_gate(session) == (False, "order_gate_unavailable")
    resp = _orders_client(session).post(
        "/api/orders",
        json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
        headers={"Idempotency-Key": "w1e-no-gate"},
    )
    assert resp.status_code == 503, resp.text
    assert engine.submitted == []


def test_paper_order_is_denied_when_real_engine_gate_denies(tmp_path):
    """Paper mode has no route gate; the engine's own gate must still hold."""
    engine = _real_engine(tmp_path)
    engine.trip("test")
    session = _FakeSession(engine, mode="paper")  # type: ignore[arg-type]
    resp = _orders_client(session).post(
        "/api/orders",
        json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
        headers={"Idempotency-Key": "w1e-paper-deny"},
    )
    assert resp.status_code in (422, 503), resp.text
    assert not any(
        str(o.status).upper().endswith(("FILLED", "SUBMITTED", "PENDING"))
        for o in engine.all_orders()
    )


def test_safety_flow_against_real_engine(tmp_path):
    """trip -> arm (409) -> reset -> arm (200) on a real ExecutionEngine."""
    engine = _real_engine(tmp_path)
    client = _safety_client(_FakeSession(engine))  # type: ignore[arg-type]

    assert (
        client.post("/api/safety/kill-switch", json={"action": "trip", "reason": "t"}).status_code
        == 200
    )
    assert engine.kill_switch is True
    assert client.post("/api/safety/live-orders", json={"action": "arm"}).status_code == 409
    assert client.post("/api/safety/kill-switch", json={"action": "reset"}).status_code == 200
    resp = client.post("/api/safety/live-orders", json={"action": "arm"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["orders_allowed"] is True


# --------------------------------------------------------------------------
# S7 — the report route builds off the event loop
# --------------------------------------------------------------------------

#: How long the report stub waits for the heartbeat before concluding the
#: loop is wedged. Only ever spent on a FAILING run — in a passing build the
#: heartbeat releases it in a fraction of a millisecond.
_REPORT_BUDGET_SECONDS = 5.0

#: The six keys ``SafetyReport.to_wire`` emits (a minimal valid report body).
_REPORT_WIRE: dict = {
    "feed": {},
    "unknown_orders": [],
    "reconciliation": {
        "last_checked_at": None,
        "totals_by_severity": {},
        "refusing_severities": [],
        "refusing": 0,
    },
    "strategies": [],
    "boot_refused": False,
    "reconciliation_checked": False,
}


def test_safety_report_builds_off_the_event_loop(monkeypatch):
    """A slow journal replay must not stall the loop (audit S7).

    ``build_safety_report`` replays the whole event store (and may read the
    venue); the sibling safety routes already wrap that class of call in
    ``asyncio.to_thread``. The invariant is behavioural: while the report is
    stuck, a heartbeat task on the *same* loop must still get to run.
    Determinism mirrors ``test_chart_backtest_off_loop`` — the stub parks on a
    threading.Event timed on its own thread, so a wedged loop fails the
    assertion instead of hanging the test.
    """
    import asyncio
    import threading

    httpx = pytest.importorskip("httpx")
    import tradex_interfaces.safety as safety_module
    from tradex_interfaces.routes.safety import router

    ticks = 0
    observed: list[int] = []
    entered = threading.Event()
    release = threading.Event()

    def _blocking_build(session):
        nonlocal ticks
        before = ticks  # captured before the signal, so no tick lands early
        entered.set()
        release.wait(_REPORT_BUDGET_SECONDS)
        # Read on the worker's own thread: what the loop managed while the
        # replay was parked. Zero means the loop never got a slice.
        observed.append(ticks - before)
        return SimpleNamespace(to_wire=lambda: dict(_REPORT_WIRE))

    monkeypatch.setattr(safety_module, "build_safety_report", _blocking_build)

    async def heartbeat() -> None:
        nonlocal ticks
        while not entered.is_set():
            # Spin without blocking, so a free loop can still get here.
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        ticks += 1
        release.set()

    async def scenario() -> httpx.Response:
        app = FastAPI()
        app.state.session = _FakeSession()
        app.include_router(router)
        transport = httpx.ASGITransport(app=app)
        beat = asyncio.create_task(heartbeat())
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                return await client.get("/api/safety/report")
        finally:
            await beat

    response = asyncio.run(scenario())

    assert observed, (
        "the route never called build_safety_report — the heartbeat test "
        "would have passed without exercising the defect"
    )
    assert observed[0] > 0, (
        "the event loop was blocked for the whole safety-report build: the "
        "full journal replay runs on the same loop as /ws/stream"
    )
    assert response.status_code == 200, response.text
    assert response.json()["boot_refused"] is False


def test_a_dry_run_does_not_finish_a_running_gap_sync() -> None:
    from tradex_interfaces.lake import gap_sync

    gap_sync.reset_gap_sync_job_for_tests()
    gap_sync._gap_sync_job["status"] = "running"
    try:
        gap_sync.record_report({"ok": True, "dry_run": True})
        assert gap_sync.gap_sync_status()["status"] == "running"
    finally:
        gap_sync.reset_gap_sync_job_for_tests()

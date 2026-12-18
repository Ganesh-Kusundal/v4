"""W4A T7: desk + options routes are thin delegations to the merged services.

Options maths behaviour itself is proven by W4C's suite; these tests pin the
route surface (paths, envelopes, error mapping). Desk behaviour is proven by
W4B's suite; here a fake-backed ``Desk`` exercises propose/confirm/cancel
through HTTP, and the unbound router must answer 503, never invent a desk.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_application.desk import Candidate, MarketEvidence  # noqa: E402
from tradex_application.desk.proposals import Desk, DeskCandidate  # noqa: E402
from tradex_application.desk.workspace import DeskState  # noqa: E402
from tradex_application.orders import build_bracket_request  # noqa: E402
from tradex_domain.enums import OrderStatus  # noqa: E402
from tradex_domain.execution import OrderReceipt  # noqa: E402
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits  # noqa: E402
from tradex_domain.value_objects import OrderId  # noqa: E402
from tradex_interfaces.desk_store import StoreBinding
from tradex_interfaces.routes.desk import create_desk_router  # noqa: E402
from tradex_interfaces.routes.options import router as options_router  # noqa: E402

BASE = {
    "entry_spot": 100,
    "expiry_days": 30,
    "risk_free_rate": 0.06,
    "volatility": 0.25,
    "multiplier": 50,
    "commission_rate": 0.001,
    "dividend_yield": 0.0,
}
LEGS = [
    {"option_type": "call", "strike": 100, "qty": 1},
    {"option_type": "call", "strike": 110, "qty": -1},
]
OBS = [
    {"strike": 90, "time_to_expiry": 0.1, "implied_volatility": 0.3},
    {"strike": 100, "time_to_expiry": 0.1, "implied_volatility": 0.2},
    {"strike": 110, "time_to_expiry": 0.1, "implied_volatility": 0.3},
]


@pytest.fixture()
def options_client() -> TestClient:
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(options_router)
    return TestClient(app)


def test_options_payoff_route(options_client: TestClient) -> None:
    resp = options_client.post("/api/options/payoff", json={**BASE, "legs": LEGS})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["summary"]["net_premium"] is not None
    assert body["greeks"]["delta"] is not None


def test_options_compare_route(options_client: TestClient) -> None:
    resp = options_client.post(
        "/api/options/strategy-compare",
        json={
            **BASE,
            "strategies": [
                {"name": "A", "legs": LEGS},
                {"name": "B", "legs": [{"option_type": "put", "strike": 95, "qty": 1}]},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["comparison"]["baseline_name"] == "A"


def test_options_surface_routes(options_client: TestClient) -> None:
    resp = options_client.post(
        "/api/options/volatility-surface",
        json={"observations": OBS, "spot": 100},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["points"]

    resp = options_client.post(
        "/api/options/volatility-surface/diagnostics",
        json={
            "observations": OBS,
            "spot": 100,
            "risk_free_rate": 0.06,
            "dividend_yield": 0.0,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["basis"] == "european_bsm_calls"


def test_options_surface_malformed_observations_422(
    options_client: TestClient,
) -> None:
    resp = options_client.post(
        "/api/options/volatility-surface",
        json={"observations": [{"strike": 100}], "spot": 100},
    )
    assert resp.status_code == 422, resp.text


# -- desk --------------------------------------------------------------------

T0 = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)
_LIMITS = RiskLimits(
    max_order_value=UNBOUNDED,
    max_position_value=UNBOUNDED,
    max_orders_per_minute=-1,
    max_daily_loss_amt=UNBOUNDED,
    max_drawdown_pct=UNBOUNDED,
)


class _Journal:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def append(self, event: Any) -> int:
        self.events.append(event)
        return len(self.events)

    def replay(self, stream: str = "orders") -> Any:
        return iter(self.events)


class _Clock:
    def now(self) -> datetime:
        return T0


@dataclass
class _Engine:
    submitted: list = field(default_factory=list)

    def submit(self, request: Any) -> OrderReceipt:
        self.submitted.append(request)
        return OrderReceipt(order_id=OrderId(value="O1"), status=OrderStatus.SUBMITTED)

    def cancel(self, order_id: Any, *, correlation_id: Any) -> Any:
        return SimpleNamespace(status=OrderStatus.CANCELLED, order_id=order_id)


def _candidate() -> Candidate:
    # Gate-passing evidence (mirrors the W4B proposals fixture): verified
    # circuit/T2T flags and a sector-news catalyst, or confirm rechecks 422.
    return Candidate(
        symbol="RELIANCE",
        planned_entry=500.0,
        planned_stop_loss=490.0,
        planned_quantity=10,
        total_capital=1_000_000.0,
        is_circuit_prone=False,
        is_t2t=False,
        is_low_free_float=False,
        corporate_action_verified=True,
        catalyst_type="Sector News",
        is_fresh_news=True,
        vwap_status="Above VWAP (Support Holding)",
        orb_breakout_with_volume=True,
        relative_strength_vs_nifty="Strong Outperformer",
    )


def _market() -> MarketEvidence:
    return MarketEvidence(
        price=500.0,
        day_change_pct=1.0,
        avg_daily_volume=5_000_000.0,
        bid_price=499.95,
        ask_price=500.05,
        atr14=7.5,
        beta=1.1,
    )


def _desk() -> Desk:
    request = build_bracket_request(
        {
            "exchange": "NSE",
            "symbol": "RELIANCE",
            "side": "BUY",
            "quantity": 10,
            "price": "500",
            "stop_loss_price": "490",
            "target_price": "520",
            "order_type": "LIMIT",
        }
    )
    broker = SimpleNamespace(
        capabilities=SimpleNamespace(supports_super_order=True)
    )
    return Desk(
        journal=_Journal(),
        clock=_Clock(),
        engine=_Engine(),
        broker=broker,
        source=lambda cid: DeskCandidate(_candidate(), _market(), request)
        if cid == "cand-1"
        else None,
        max_drift_pct=2.0,
    )


@pytest.fixture()
def desk_client() -> TestClient:
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(
        create_desk_router(
            _desk(),
            binding=StoreBinding(_LIMITS),
        )
    )
    return TestClient(app)


def test_desk_unbound_answers_503() -> None:
    from fastapi import FastAPI
    from tradex_interfaces.routes.desk import router as unbound_router

    app = FastAPI()
    app.include_router(unbound_router)
    client = TestClient(app)
    assert client.post("/api/desk/propose", json={"candidate_id": "x"}).status_code == 503
    assert client.get("/api/desk/state").status_code == 503


def test_desk_propose_confirm_cancel(desk_client: TestClient) -> None:
    missing = desk_client.post("/api/desk/propose", json={"candidate_id": "nope"})
    assert missing.status_code == 404, missing.text

    proposed = desk_client.post("/api/desk/propose", json={"candidate_id": "cand-1"})
    assert proposed.status_code == 200, proposed.text
    proposal = proposed.json()
    assert proposal["state"] == "proposed"
    assert proposal["fee_schedule"] == "unverified"

    fetched = desk_client.get(f"/api/desk/proposals/{proposal['proposal_id']}")
    assert fetched.status_code == 200, fetched.text

    confirmed = desk_client.post(
        f"/api/desk/proposals/{proposal['proposal_id']}/confirm"
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["order_id"] == "O1"

    cancelled = desk_client.post(
        "/api/desk/orders/O1/cancel", json={"idempotency_key": "k1"}
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"].upper() == "CANCELLED"


def test_desk_evaluate_route(desk_client: TestClient) -> None:
    resp = desk_client.post(
        "/api/desk/evaluate",
        json={
            "candidate": {
                "symbol": "RELIANCE",
                "planned_entry": 500.0,
                "planned_stop_loss": 490.0,
                "planned_quantity": 10,
                "total_capital": 1000000.0,
            },
            "market": {
                "price": 500.0,
                "day_change_pct": 1.0,
                "avg_daily_volume": 5000000.0,
                "bid_price": 499.0,
                "ask_price": 501.0,
                "atr14": 10.0,
            },
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "passed_count" in body
    assert body["fee_schedule"] == "unverified"


def test_desk_state_and_heatmap_routes(desk_client: TestClient) -> None:
    state = desk_client.get("/api/desk/state")
    assert state.status_code == 200, state.text
    assert state.json()["passing_count"] == 0

    synced = desk_client.post(
        "/api/desk/workspace/heatmap",
        json={
            "as_of": "2026-12-14",
            "sectors": [
                {"sector": "Bank", "change_pct": 1.5, "status": "Bullish"}
            ],
        },
    )
    assert synced.status_code == 200, synced.text
    body = synced.json()
    assert body["as_of"] == "2026-12-14"
    assert body["sectors"][0]["sector"] == "Bank"

"""With no login, the Host header check is what stops DNS rebinding."""

from fastapi.testclient import TestClient
from tradex_interfaces.fastapi_app import create_app


def test_foreign_host_header_is_refused() -> None:
    client = TestClient(create_app())
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/live", headers={"Host": "127.0.0.1:8000"}).status_code == 200
    assert client.get("/health/live", headers={"Host": "evil.example"}).status_code == 400


def test_cross_origin_mutation_is_refused() -> None:
    """A no-cors POST from a hostile page carries an Origin the API rejects."""
    client = TestClient(create_app())
    response = client.post(
        "/api/options/payoff",
        json={},
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "origin_not_allowed"


def test_ui_origin_mutation_passes_the_origin_guard() -> None:
    """The configured UI origin may mutate; a bad body still 422s downstream."""
    client = TestClient(create_app())
    response = client.post(
        "/api/options/payoff",
        json={},
        headers={"Origin": "http://localhost:5173"},
    )
    assert response.status_code == 422


def test_cross_origin_get_is_not_the_guards_business() -> None:
    """Reads stay governed by CORS; the guard only refuses mutations."""
    client = TestClient(create_app())
    response = client.get(
        "/health/live", headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 200


def test_options_payoff_accepts_what_the_options_page_sends() -> None:
    # The page sends a display label and no dividend yield.
    body = {
        "legs": [{"option_type": "call", "strike": 100, "qty": 1}],
        "entry_spot": 100, "expiry_days": 30, "risk_free_rate": 0.05,
        "volatility": 0.3, "multiplier": 100, "underlying_qty": 0,
        "commission_rate": 0.001, "label": None, "alternatives": [],
    }
    response = TestClient(create_app()).post("/api/options/payoff", json=body)
    assert response.status_code == 200, response.text

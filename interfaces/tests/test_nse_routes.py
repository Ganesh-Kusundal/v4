"""``GET /api/market/nse/{view}``: a fixed list of questions to NSE's MCP servers."""

from __future__ import annotations

import json

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.routes.nse import router  # noqa: E402
from tradex_market_data.nse_mcp import SERVERS, NseError  # noqa: E402


@pytest.fixture
def nse(monkeypatch):
    """Records each question; ``answer`` is NSE's text, or the error it raises."""

    class Fake:
        asked: list[tuple] = []
        answer: str | Exception = '{"nseTimestamp": "28-Dec-2026 15:20:33"}'

    fake = Fake()
    fake.asked = []

    def call_as(server):
        def call(tool, args):
            fake.asked.append((server, tool, args))
            if isinstance(fake.answer, Exception):
                raise fake.answer
            return {"at": 1_798_451_433.0, "ms": 5, "text": fake.answer}

        return call

    for name, server in SERVERS.items():
        monkeypatch.setattr(server, "call", call_as(name))
    return fake


@pytest.fixture
def client():
    app = fastapi.FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.mark.parametrize(
    ("path", "question"),
    [
        ("summary", ("live", "cm_get_market_wrap", {})),
        ("opening", ("live", "cm_get_open_bell", {})),
        ("closing", ("live", "cm_get_closing_bell", {})),
        ("indices", ("live", "cm_get_live_indices", {})),
        ("valuation", ("eod", "get_index_valuation", {"indexName": "Nifty 50", "months": 60})),
        (
            "valuation?index=Nifty%20Bank",
            ("eod", "get_index_valuation", {"indexName": "Nifty Bank", "months": 60}),
        ),
        ("corporate-actions?symbol=m%26m", ("eod", "get_corporate_actions", {"symbol": "M&M"})),
        ("quote?symbol=reliance", ("live", "cm_get_stock_quote", {"symbol": "RELIANCE"})),
    ],
)
def test_each_view_is_one_question_to_nse(client, nse, path, question) -> None:
    body = client.get(f"/api/market/nse/{path}").json()
    assert nse.asked == [question]
    assert body["source"] == "NSE"
    assert body["view"] == path.split("?")[0]
    assert body["fetched_at"].endswith("+00:00")
    assert body["data"] == {"nseTimestamp": "28-Dec-2026 15:20:33"}


@pytest.mark.parametrize(
    "path",
    [
        "force_gc",
        "corporate-actions",
        "corporate-actions?symbol=A/B",
        "quote",
        "valuation?index=%3Cb%3E",
    ],
)
def test_anything_else_is_refused_before_nse_is_asked(client, nse, path) -> None:
    assert client.get(f"/api/market/nse/{path}").status_code == 422
    assert nse.asked == []


@pytest.mark.parametrize(
    ("path", "answer", "status", "detail"),
    [
        ("summary", NseError("NSE's server did not answer."), 502, "did not answer"),
        ("summary", "Market data is being updated", 502, "could not be read"),
        ("summary", "[]", 502, "could not be read"),
        ("summary", json.dumps({"error": "no session today"}), 502, "no session today"),
        ("valuation?index=Nope", json.dumps({"error": "No data for index 'Nope'"}), 404, "Nope"),
    ],
)
def test_a_failure_says_why_instead_of_passing_as_data(
    client, nse, path, answer, status, detail
) -> None:
    nse.answer = answer
    response = client.get(f"/api/market/nse/{path}")
    assert response.status_code == status
    assert detail in response.json()["detail"]


def test_a_quote_carries_the_opening_gap_and_no_other_view_does(client, nse) -> None:
    nse.answer = json.dumps(
        {
            "updatedAt": "2026-12-29T03:42:32.698690835Z",
            "stock": {
                "openPrice": 1231.0,
                "highPrice": 1231.0,
                "lowPrice": 1231.0,
                "preClosePrice": 1230.4,
                "latestTimestamp": "2026-12-28 16:00:27",
            },
        }
    )
    assert client.get("/api/market/nse/quote?symbol=RELIANCE").json()["gap"] == {
        "phase": "pre-open",
        "pct": 0.05,
    }
    assert client.get("/api/market/nse/summary").json()["gap"] is None


def test_the_app_serves_it(nse) -> None:
    from tradex_interfaces.fastapi_app import create_app

    assert TestClient(create_app()).get("/api/market/nse/summary").json()["view"] == "summary"

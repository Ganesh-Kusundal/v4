"""W4A T8 ports: market overview service+route, heatmap sync consumption,
research artifacts over the agent entity store, portfolio CSV export, and
the consumed (not duplicated) slim ``/v1`` compat routes.
"""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_agent.store import AgentStore  # noqa: E402
from tradex_application.desk.indicators import Bar  # noqa: E402
from tradex_application.desk.workspace import DeskState  # noqa: E402
from tradex_application.market_overview import (  # noqa: E402
    compute_indian_heatmap,
    get_market_overview,
)
from tradex_domain.execution import Position  # noqa: E402
from tradex_domain.instruments import Equity  # noqa: E402
from tradex_domain.value_objects import Money, Price, Quantity  # noqa: E402
from tradex_interfaces.routes import portfolio as portfolio_routes  # noqa: E402
from tradex_interfaces.routes.artifacts import router as artifacts_router  # noqa: E402
from tradex_interfaces.routes.market_overview import (  # noqa: E402
    create_market_overview_router,
)


def _bars(n: int = 90, start: float = 100.0, step: float = 0.5) -> list[Bar]:
    out: list[Bar] = []
    day = date(2026, 9, 1)
    for _ in range(n):
        close = start + step * len(out)
        out.append(
            Bar(
                time=day.isoformat(),
                open=close,
                high=close + 1,
                low=close - 1,
                close=close,
                volume=1000.0,
            )
        )
        day += timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
    return out


def _loader(symbol: str, days: int) -> tuple[list[Bar], str]:
    if symbol in ("NIFTY", "BANKNIFTY", "^NSEI", "^BSESN", "^NSEBANK"):
        return _bars(), "datalake"
    if symbol == "INDIAVIX":
        return _bars(start=18.0, step=-0.05), "datalake"
    return [], "unavailable"


# -- service -----------------------------------------------------------------


def test_overview_shape_and_honest_nulls() -> None:
    payload = get_market_overview(_loader, range_input="bogus", market_input="IN")
    assert payload["range"] == "3M"  # invalid range falls back, as Node
    assert payload["currency"] == "INR"
    nifty = next(i for i in payload["indices"] if i["symbol"] == "NIFTY")
    assert nifty["source"] == "datalake"
    assert nifty["sparkline"]
    sensex = next(i for i in payload["indices"] if i["symbol"] == "SENSEX")
    assert sensex["source"] == "unavailable"
    assert sensex["last"] == 0.0
    assert payload["breadth"]["regime"] in ("Risk-On", "Defensive", "Balanced", None)


def test_overview_no_data_regime_is_null() -> None:
    payload = get_market_overview(lambda s, d: ([], "unavailable"))
    assert payload["breadth"]["regime"] is None
    assert payload["breadth"]["vix_level"] is None
    assert payload["breadth"]["avg_vol_pct"] is None
    assert payload["breadth"]["total"] == 0


#: A row of the lake breadth scan (``lake_query._run_breadth``).
_BREADTH_ROW = {
    "date": "2026-12-24",
    "total_symbols": 500,
    "above_dma": 210,
    "pct_above_dma": 42.0,
    "advances": 188,
    "declines": 308,
}


def _counts(breadth: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(breadth[k] for k in ("advancers", "decliners", "total", "as_of"))


def test_overview_breadth_counts_stocks_not_index_tiles() -> None:
    payload = get_market_overview(_loader, stock_breadth=lambda: _BREADTH_ROW)
    assert _counts(payload["breadth"]) == (188, 308, 500, "2026-12-24")


def test_overview_breadth_is_empty_without_a_stock_count() -> None:
    # Live index tiles are present here; they are not breadth.
    for payload in (
        get_market_overview(_loader),
        get_market_overview(_loader, stock_breadth=lambda: None),
        # NSE stocks say nothing about the global page.
        get_market_overview(
            lambda s, d: (_bars(), "yahoo"),
            market_input="GLOBAL",
            stock_breadth=lambda: _BREADTH_ROW,
        ),
    ):
        assert _counts(payload["breadth"]) == (0, 0, 0, None)


def test_latest_breadth_is_the_newest_row_and_survives_a_failed_scan(monkeypatch) -> None:
    import duckdb
    from tradex_interfaces.lake import screeners
    from tradex_interfaces.lake import store as lake_store

    def answer(result: Any) -> Any:
        def scan(dma: int, days: int) -> dict[str, Any]:
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(screeners, "run_breadth", scan)
        lake_store.invalidate_lake_cache()
        return screeners.latest_breadth()

    older = {**_BREADTH_ROW, "date": "2026-12-23"}
    assert answer({"ok": True, "rows": [_BREADTH_ROW, older]}) == _BREADTH_ROW
    assert answer({"ok": False, "error": "empty_datalake", "rows": []}) is None
    assert answer(OSError("partition replaced while reading")) is None
    assert answer(duckdb.IOException("no files found")) is None
    lake_store.invalidate_lake_cache()


def test_app_route_and_chat_tool_share_the_stock_breadth(monkeypatch) -> None:
    from tradex_agent import services, tools
    from tradex_interfaces.fastapi_app import create_app
    from tradex_interfaces.lake import screeners
    from tradex_interfaces.routes import market_overview

    monkeypatch.setattr(screeners, "latest_breadth", lambda: _BREADTH_ROW)
    monkeypatch.setattr(market_overview, "datalake_loader", _loader)
    services._resolved.pop("overview_loader", None)
    try:
        page = TestClient(create_app()).get("/api/market/overview").json()
        chat = tools.market_overview_tiles()
    finally:
        services._resolved.pop("overview_loader", None)
    assert _counts(page["breadth"]) == (188, 308, 500, "2026-12-24")
    assert chat["breadth"] == page["breadth"]


def test_heatmap_service_sectors() -> None:
    result = compute_indian_heatmap(_loader)
    assert result.payload["market"] == "IN"
    names = [s["sector"] for s in result.payload["sectors"]]
    assert names == [s.sector for s in result.sectors]
    assert len(set(names)) == 16
    banking = result.payload["sectors"][0]
    assert banking["sector"] == "Banking"
    assert banking["status"] in ("Strong", "Mixed", "Weak")


def test_every_heatmap_index_is_kept_in_the_lake() -> None:
    from tradex_application.market_overview import _HEATMAP_SECTORS
    from tradex_interfaces.routes.market_overview import _LAKE_ALIASES
    from tradex_market_data.paths import BENCHMARK_SYMBOLS

    lake = {_LAKE_ALIASES.get(sym, sym.replace(" ", "")) for _, sym, _ in _HEATMAP_SECTORS}
    assert lake - set(BENCHMARK_SYMBOLS) == set()


def test_every_sector_peer_is_a_current_nifty_500_stock() -> None:
    from tradex_application.desk.workspace import _DEFAULT_SECTORS
    from tradex_application.market_overview import _HEATMAP_SECTORS
    from tradex_domain.universe import load_universe

    peers = {p for *_, names in _HEATMAP_SECTORS for p in names}
    peers |= {p for s in _DEFAULT_SECTORS for p in s.liquid_peers}
    assert peers - {inst.symbol for inst in load_universe("nifty500")} == set()


# -- routes ------------------------------------------------------------------


@pytest.fixture()
def overview_client() -> TestClient:
    from fastapi import FastAPI

    app = FastAPI()
    synced: list[DeskState] = []
    app.include_router(
        create_market_overview_router(
            loader=_loader,
            state_provider=lambda: DeskState(),
            state_sink=synced.append,
        )
    )
    client = TestClient(app)
    client.synced = synced  # type: ignore[attr-defined]
    return client


def test_overview_routes(overview_client: TestClient) -> None:
    resp = overview_client.get("/api/market/overview?range=1M&market=IN")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["range"] == "1M"
    assert body["indices"]

    heat = overview_client.get("/api/market/heatmap")
    assert heat.status_code == 200, heat.text
    assert heat.json()["sectors"]
    # The computed sectors were synced into desk state through W4B's service.
    assert overview_client.synced  # type: ignore[attr-defined]
    assert overview_client.synced[0].sectors  # type: ignore[attr-defined]


# -- artifacts ---------------------------------------------------------------


@pytest.fixture()
def artifacts_client(tmp_path: Any) -> TestClient:
    from fastapi import FastAPI

    app = FastAPI()
    app.state.agent_store = AgentStore(tmp_path / "agent.db")
    app.include_router(artifacts_router)
    return TestClient(app)


def test_artifact_lifecycle_and_compare(artifacts_client: TestClient) -> None:
    first = artifacts_client.post(
        "/api/research/artifacts",
        json={
            "artifact_id": "art-1",
            "subject": "Banking outlook",
            "content": "line one\nline two\n",
        },
    )
    assert first.status_code == 200, first.text
    rev1 = first.json()["revision"]
    assert rev1["revision_number"] == 1
    assert rev1["evidence_missing"] is True
    assert rev1["verification_status"] == "unverified"

    second = artifacts_client.post(
        "/api/research/artifacts",
        json={"artifact_id": "art-1", "content": "line one\nline CHANGED\n"},
    )
    rev2 = second.json()["revision"]
    assert rev2["revision_number"] == 2
    assert rev2["previous_revision_id"] == rev1["revision_id"]

    listing = artifacts_client.get("/api/research/artifacts?query=banking")
    assert listing.status_code == 200, listing.text
    assert listing.json()["count"] == 2

    one = artifacts_client.get("/api/research/artifacts/art-1")
    assert one.status_code == 200, one.text
    assert len(one.json()["revisions"]) == 2

    by_rev = artifacts_client.get(
        f"/api/research/artifacts/revision/{rev2['revision_id']}"
    )
    assert by_rev.status_code == 200, by_rev.text

    compare = artifacts_client.get(
        "/api/research/artifacts/art-1/compare",
        params={
            "from_revision_id": rev1["revision_id"],
            "to_revision_id": rev2["revision_id"],
        },
    )
    assert compare.status_code == 200, compare.text
    comparison = compare.json()["comparison"]
    assert comparison["content"]["changed"] is True
    assert "-line two" in comparison["content"]["diff"]
    assert "+line CHANGED" in comparison["content"]["diff"]

    missing = artifacts_client.get(
        "/api/research/artifacts/art-1/compare",
        params={"from_revision_id": "nope", "to_revision_id": rev2["revision_id"]},
    )
    assert missing.status_code == 404

    export = artifacts_client.get("/api/research/artifacts/art-1/export?format=markdown")
    assert export.status_code == 200, export.text
    body = export.json()
    assert body["filename"] == "art-1.md"
    assert body["sha256"] == hashlib.sha256(body["content"].encode()).hexdigest()
    assert "line CHANGED" in body["content"]


# -- CSV export ---------------------------------------------------------------


def test_portfolio_csv_export(monkeypatch: pytest.MonkeyPatch) -> None:
    position = Position(
        instrument=Equity.of("NSE", "RELIANCE"),
        quantity=Quantity(Decimal("10")),
        avg_price=Price(Decimal("100.25")),
        realized_pnl=Money(amount=Decimal("0")),
        unrealized_pnl=Money(amount=Decimal("25.50")),
        mark_price=Price(Decimal("102.80")),
    )
    monkeypatch.setattr(
        portfolio_routes,
        "get_session_portfolio",
        lambda session: SimpleNamespace(positions=[position]),
    )

    from fastapi import FastAPI

    app = FastAPI()
    app.state.session = SimpleNamespace(broker_id="paper")
    app.include_router(portfolio_routes.router)
    client = TestClient(app)

    resp = client.get("/api/portfolio/export.csv")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/csv")
    lines = resp.text.strip().splitlines()
    assert lines[0] == (
        "symbol,broker,kind,instrument,quantity,avg_price,ltp,"
        "market_value_inr,unrealized_pnl_inr"
    )
    assert lines[1] == "RELIANCE,paper,long,NSE:RELIANCE,10,100.25,102.80,1028.00,25.5"


# -- consumed compat routes ---------------------------------------------------


def test_compat_slim_routes_registered_once() -> None:
    from tradex_interfaces.fastapi_app import create_app

    paths = create_app().openapi()["paths"]
    assert "/api/market/news" in paths
    for absent in (
        "/v1/expired/options/{underlying}",
        "/v1/expired/futures/{underlying}",
        "/v1/expired/candles",
    ):
        assert absent not in paths, absent
    assert not [p for p in paths if p.startswith("/v1/")]

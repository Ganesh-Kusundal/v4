"""/v1/fundamentals routes: envelope shape, batch partial failure, auth, gating.

Rulings applied (X1-X9): GET returns the single payload dict (items[0]); the
batch route wraps ``{"items": [...]}`` and degrades per id — a failing
instrument carries ``{"instrument": ..., "error": {...}}`` while siblings
succeed with HTTP 200 (design spec §5). ``app.state.fundamentals is None``
(FUND_ENABLED=false, Task 10 wiring) is a 503, not an AttributeError. The
route normalizes ``source`` (``"AUTO "`` must hit the service's exact ``auto``
set) and always passes ``derive=svc._derive_ltp`` — with no QuoteService wired
the derived block is null-arms, not absent.

Deviation from the plan's draft harness: the service is built with one empty
``FakeProvider`` instead of ``providers=[]`` — with zero providers an unknown
instrument hits the "no fundamentals provider enabled" 503 arm of
``_load_snapshot`` before the 404 arm, and the spec (and the brief's own
``test_unknown_is_404``) requires ``instrument_not_found``. The fixture also
carries ``industry`` so the default all-fields request is genuinely complete.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from functools import partial

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from gateway_support import FakeBroker, gateway_config
from starlette.responses import Response as StarletteResponse
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_gateway.auth import TokenBucket, check_api_key
from tradex_gateway.brokers import BrokerRuntime
from tradex_gateway.config import FundamentalsConfig
from tradex_gateway.directory import InstrumentDirectory
from tradex_gateway.errors import GatewayError
from tradex_gateway.fundamentals import FundamentalsService
from tradex_gateway.routes import fundamentals as fund_routes
from tradex_gateway.routes.deps import _run
from tradex_market_data.fundamentals.store import FundamentalsStore

_Y_FRESH = date.today() - timedelta(days=1)  # inside the default 7-day stale window


class FakeProvider:
    """FundamentalsProvider double; empty ``snaps`` means "provider knows nothing"."""

    def __init__(self, name="yahoo", snaps=()):
        self.name = name
        self._snaps = list(snaps)

    def supports(self, capability: str) -> bool:
        return True

    def fetch(self, ids):
        want = {str(i) for i in ids}
        return [s for s in self._snaps if str(s.instrument_id) in want]


def _reliance_snap(symbol="RELIANCE", source="nse"):
    return FundamentalsSnapshot(
        InstrumentId.equity("NSE", symbol),
        _Y_FRESH,
        source,
        float_shares=6_637_879_195,
        shares_outstanding=6_770_988_900,
        face_value=Decimal("10.00"),
        sector="Energy",
        industry="Oil & Gas Refining & Marketing",
        isin="INE002A01018",
    )


def _app(tmp_path, api_key=None, providers=None, **fund_cfg):
    broker = FakeBroker("upstox")
    runtimes = {broker.name: BrokerRuntime(broker.name, broker)}
    cfg = gateway_config(api_key=api_key, allow_anon=api_key is None)
    app = FastAPI()
    app.state.config = cfg
    app.state.executor = None  # _run: use the loop's default pool
    app.state.directory = InstrumentDirectory(runtimes)
    fcfg = FundamentalsConfig(store_dir=str(tmp_path), **fund_cfg)
    store = FundamentalsStore(tmp_path)
    store.upsert([_reliance_snap()])
    svc = FundamentalsService(
        app.state.directory,
        store,
        [FakeProvider()] if providers is None else providers,
        fcfg,
    )
    app.state.fundamentals = svc
    app.state.quotes = None
    app.state.limiter = TokenBucket(1000, 1000)
    app.state.metrics = type("M", (), {"inc": lambda *a, **k: None})()
    app.state.run = partial(_run, app.state)
    app.include_router(fund_routes.router)

    # Mirror tradex_gateway.app.create_app's GatewayError → envelope handler so
    # a raising GET surfaces 404/422/503 exactly like the mounted app would.
    @app.exception_handler(GatewayError)
    async def _gateway_error(_: Request, exc: GatewayError) -> StarletteResponse:
        return JSONResponse(exc.to_envelope(), status_code=exc.status)

    # replicate the gateway key check for /v1/*
    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/v1/"):
            try:
                check_api_key(request.headers.get("x-api-key"), cfg)
            except GatewayError as exc:
                return JSONResponse(exc.to_envelope(), status_code=exc.status)
        return await call_next(request)

    return app


def test_get_returns_fields_and_coverage(tmp_path):
    client = TestClient(_app(tmp_path))
    r = client.get("/v1/fundamentals/NSE:RELIANCE")
    assert r.status_code == 200
    body = r.json()
    assert body["instrument"] == "NSE:RELIANCE"
    assert body["fields"]["float_shares"] == 6_637_879_195
    assert body["coverage"]["complete"] is True
    assert body["degraded"] is False
    assert body["cached"] is True


def test_batch_partial_failure(tmp_path):
    client = TestClient(_app(tmp_path))
    r = client.post(
        "/v1/fundamentals/batch",
        json={"instruments": ["NSE:RELIANCE", "NSE:GHOST"], "fields": "sector,isin"},
    )
    assert r.status_code == 200
    items = r.json()["items"]
    ok = [i for i in items if "fields" in i]
    bad = [i for i in items if "error" in i]
    assert len(ok) == 1 and len(bad) == 1
    assert bad[0]["error"]["code"] == "instrument_not_found"
    assert items[0]["instrument"] == "NSE:RELIANCE"  # input order preserved
    assert items[1]["instrument"] == "NSE:GHOST"
    assert ok[0]["coverage"]["requested"] == ["sector", "isin"]


def test_unknown_is_404(tmp_path):
    client = TestClient(_app(tmp_path))
    r = client.get("/v1/fundamentals/NSE:GHOST")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "instrument_not_found"


def test_bad_field_is_422(tmp_path):
    client = TestClient(_app(tmp_path))
    r = client.get("/v1/fundamentals/NSE:RELIANCE?fields=eps")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "unsupported_field"


def test_batch_bad_field_is_one_422_not_a_per_id_error(tmp_path):
    """F3: request-level state fails the request, not each item.

    ``fields`` is not per-instrument, so validating it inside the per-id loop answered
    HTTP 200 with N identical ``unsupported_field`` items — a client that typo'd one
    field name got a successful-looking envelope describing nothing but its own typo.
    """
    client = TestClient(_app(tmp_path))
    r = client.post(
        "/v1/fundamentals/batch",
        json={"instruments": ["NSE:RELIANCE", "NSE:GHOST"], "fields": "sector,eps"},
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "unsupported_field"
    assert "items" not in r.json()


def test_requires_api_key(tmp_path):
    client = TestClient(_app(tmp_path, api_key="secret"))
    assert client.get("/v1/fundamentals/NSE:RELIANCE").status_code == 401
    assert client.post("/v1/fundamentals/batch", json={"instruments": []}).status_code == 401
    ok = client.get("/v1/fundamentals/NSE:RELIANCE", headers={"x-api-key": "secret"})
    assert ok.status_code == 200


def test_disabled_service_is_503(tmp_path):
    app = _app(tmp_path)
    app.state.fundamentals = None  # FUND_ENABLED=false (Task 10 wiring)
    client = TestClient(app)
    r = client.get("/v1/fundamentals/NSE:RELIANCE")
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "fundamentals_unavailable"
    b = client.post("/v1/fundamentals/batch", json={"instruments": ["NSE:RELIANCE"]})
    assert b.status_code == 503
    assert b.json()["error"]["code"] == "fundamentals_unavailable"


def test_source_query_is_normalized(tmp_path):
    """``?source=AUTO%20`` must merge (hit the service's exact ``auto`` set)."""
    providers = [FakeProvider("yahoo", snaps=[_reliance_snap(symbol="TCS")])]
    client = TestClient(_app(tmp_path, providers=providers))
    r = client.get("/v1/fundamentals/NSE:TCS?source=AUTO%20")
    assert r.status_code == 200, r.text
    assert r.json()["fields"]["float_shares"] == 6_637_879_195
    # A name no provider answers to selects nothing; INFY is cold (never filled).
    cold = client.get("/v1/fundamentals/NSE:INFY?source=nope")
    assert cold.status_code == 503
    assert cold.json()["error"]["code"] == "fundamentals_unavailable"


def test_derived_null_arms_without_quotes(tmp_path):
    """X6: derive is passed unconditionally; unwired quotes → null-arms, not absent."""
    client = TestClient(_app(tmp_path))
    body = client.get("/v1/fundamentals/NSE:RELIANCE").json()
    assert body["derived"] == {"market_cap": None, "free_float_pct": None}
    item = client.post("/v1/fundamentals/batch", json={"instruments": ["NSE:RELIANCE"]}).json()[
        "items"
    ][0]
    assert item["derived"] == {"market_cap": None, "free_float_pct": None}


def test_batch_max_applies_to_total(tmp_path):
    client = TestClient(_app(tmp_path, batch_max=2))
    r = client.post(
        "/v1/fundamentals/batch",
        json={"instruments": ["NSE:RELIANCE", "NSE:GHOST", "NSE:TCS"]},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_request"
    assert "at most 2" in r.json()["error"]["message"]


def test_refresh_accepts_int_and_truthy_strings(tmp_path):
    client = TestClient(_app(tmp_path))
    for flag in ("1", "true"):
        r = client.get(f"/v1/fundamentals/NSE:RELIANCE?refresh={flag}")
        assert r.status_code == 200, r.text
        # refresh bypasses the store short-circuit; the empty provider degrades.
        assert r.json()["degraded"] is True
        assert r.json()["cached"] is False
    assert client.get("/v1/fundamentals/NSE:RELIANCE?refresh=0").json()["cached"] is True


def test_fundamentals_router_mounted(tmp_path):
    from tradex_gateway.app import create_app

    app = create_app(gateway_config(), runtimes={})
    # fastapi>=0.141 keeps include_router lazy (_IncludedRouter wrappers);
    # same enumeration idiom as test_api.test_market_data_surface_parity.
    paths = set()
    for route in app.routes:
        if getattr(route, "path", None):
            paths.add(route.path)
        original = getattr(route, "original_router", None)
        if original is not None:
            paths.update(getattr(r, "path", None) for r in original.routes)
    paths.discard(None)
    assert "/v1/fundamentals/{instrument_id}" in paths
    assert "/v1/fundamentals/batch" in paths
    # _wire builds the service on startup; store_dir is pointed at tmp_path so
    # the boot never creates the real datalake directory (ruling: tests that
    # need a custom config override app.state.fund_config before _wire runs).
    app.state.fund_config = FundamentalsConfig(store_dir=str(tmp_path))
    with TestClient(app):
        assert app.state.fundamentals is not None
        # Task 10 wiring: the service must read the same QuoteService the app
        # serves, or derived market cap silently loses live LTP after a refactor.
        assert app.state.fundamentals._quotes is app.state.quotes

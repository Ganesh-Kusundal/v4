"""Task 13 (C): chart compute POSTs require auth when a key is configured.

The four read-shaped compute POSTs — ``indicators/compute``,
``transforms/{id}``, ``profiles/{id}``, ``seasonality`` — burn lake reads
and indicator CPU. They stayed anonymous after the money-mutation gating
(T1) because they are GET-shaped in effect, but an anonymous caller with
a key configured must not be able to spend that CPU. ``require_auth`` is
fail-open when no key is configured, so keyless local behaviour is
unchanged; GETs stay public per the README contract.
"""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402


@pytest.fixture(autouse=True)
def _hermetic_workspace_db(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADEX_WORKSPACE_DB", str(tmp_path / "workspace.sqlite"))


def _bar(i: int) -> dict:
    return {
        "time": 1788267000 + i * 60,
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "volume": 1000.0,
    }


_BARS = [_bar(i) for i in range(5)]

#: (path, body) for every chart compute POST. Windows for the two
#: lake-backed endpoints are deliberately in 1998 (outside any coverage):
#: an authorised call answers 200 with an empty result, so "allowed" is
#: distinguishable from "refused" without depending on the local lake.
_COMPUTE_POSTS = [
    (
        "/api/charts/indicators/compute",
        {
            "id": "sma",
            "exchange": "NSE",
            "symbol": "RELIANCE",
            "interval": "5m",
            "from": 883612800,
            "to": 884688000,
        },
    ),
    ("/api/charts/transforms/heikin-ashi", {"bars": _BARS}),
    ("/api/charts/profiles/volume-profile", {"bars": _BARS}),
    (
        "/api/charts/seasonality",
        {
            "exchange": "NSE",
            "symbol": "RELIANCE",
            "interval": "D",
            "from": 883612800,
            "to": 884688000,
        },
    ),
]


def _client(api_key: str | None = "test-key") -> TestClient:
    return TestClient(create_app(session=None, api_key=api_key))


@pytest.mark.parametrize(("path", "body"), _COMPUTE_POSTS)
def test_compute_post_anonymous_refused_when_key_configured(path, body) -> None:
    resp = _client().post(path, json=body)
    assert resp.status_code in (401, 403), (path, resp.status_code, resp.text)


@pytest.mark.parametrize(("path", "body"), _COMPUTE_POSTS)
def test_compute_post_wrong_key_refused(path, body) -> None:
    resp = _client().post(path, json=body, headers={"X-API-Key": "wrong-key"})
    assert resp.status_code in (401, 403), (path, resp.status_code, resp.text)


@pytest.mark.parametrize(("path", "body"), _COMPUTE_POSTS)
def test_compute_post_valid_key_allowed(path, body) -> None:
    resp = _client().post(path, json=body, headers={"X-API-Key": "test-key"})
    assert resp.status_code not in (401, 403), (path, resp.status_code, resp.text)
    assert resp.status_code == 200, (path, resp.text)


@pytest.mark.parametrize(("path", "body"), _COMPUTE_POSTS)
def test_compute_post_no_key_configured_unchanged(path, body) -> None:
    resp = _client(api_key=None).post(path, json=body)
    assert resp.status_code == 200, (path, resp.text)


def test_compute_post_session_cookie_allowed_without_csrf_token() -> None:
    """Browser chart clients authenticate by session cookie and post compute
    bodies without a CSRF token: require_auth accepts the cookie, and no
    CSRF dependency is wired on these read-shaped POSTs."""
    app = create_app(session=None, api_key="test-key")
    raw_id, _record = app.state.session_store.create("operator")
    client = TestClient(app)
    client.cookies.set("tradex_session", raw_id)
    resp = client.post("/api/charts/transforms/heikin-ashi", json={"bars": _BARS})
    assert resp.status_code == 200, resp.text


def test_chart_gets_stay_public_when_key_configured() -> None:
    client = _client()
    assert client.get("/api/charts/indicators").status_code == 200
    assert client.get("/api/charts/symbols").status_code == 200

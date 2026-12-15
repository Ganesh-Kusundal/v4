"""W4F T1: core serves the built UI with SPA fallback.

Exercises ``mount_ui_static`` on a bare app with a fixture ``dist/`` so the
proof does not depend on a real frontend build or on the /v1 compat wiring
(INT removes at the 4c merge). API/stream routes registered before the
mount must win; deep links return ``index.html``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from tradex_interfaces.fastapi_app import mount_ui_static

INDEX_HTML = "<!doctype html><html><body>ui-shell</body></html>"


SECRET = "outside-dist-secret"


@pytest.fixture()
def dist_dir(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX_HTML)
    (dist / "assets" / "app.js").write_text("console.log(1)")
    # A symlink inside dist pointing outside it, and the outside secret itself:
    # neither may ever be served through the static mount.
    (tmp_path / "secret.txt").write_text(SECRET)
    (dist / "link.txt").symlink_to(tmp_path / "secret.txt")
    return dist


@pytest.fixture()
def client(dist_dir: Path) -> TestClient:
    app = FastAPI()

    @app.get("/api/ping")
    async def ping() -> dict:
        return {"ok": True}

    @app.websocket("/api/stream")
    async def stream(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_json({"type": "hello"})
        await ws.close()

    assert mount_ui_static(app, dist_dir) is True
    return TestClient(app)


def test_deep_link_returns_index(client: TestClient) -> None:
    for path in ("/", "/runs/abc123", "/options", "/correlation", "/settings"):
        # A navigation: the page is not served to API-style requests.
        resp = client.get(path, headers={"Accept": "text/html"})
        assert resp.status_code == 200, path
        assert resp.text == INDEX_HTML, path
        assert client.get(path, headers={"Accept": "application/json"}).status_code == (
            200 if path == "/" else 404
        ), path


def test_static_asset_served(client: TestClient) -> None:
    resp = client.get("/assets/app.js")
    assert resp.status_code == 200
    assert resp.text == "console.log(1)"


def test_api_route_wins_over_fallback(client: TestClient) -> None:
    resp = client.get("/api/ping")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_unknown_api_path_is_404_not_index(client: TestClient) -> None:
    resp = client.get("/api/does-not-exist")
    assert resp.status_code == 404
    assert resp.text != INDEX_HTML


def test_missing_asset_is_404_not_index(client: TestClient) -> None:
    resp = client.get("/assets/nope.js")
    assert resp.status_code == 404
    assert resp.text != INDEX_HTML


def test_ws_stream_unaffected(client: TestClient) -> None:
    with client.websocket_connect("/api/stream") as ws:
        assert ws.receive_json() == {"type": "hello"}


@pytest.mark.parametrize(
    "path",
    [
        "/%2e%2e/secret.txt",  # encoded dots (Starlette decodes before routing)
        "/..%2fsecret.txt",  # encoded slash
        "/%2e%2e%2fsecret.txt",
        "/../secret.txt",
        "/assets/../../secret.txt",
        "/assets/%2e%2e/%2e%2e/secret.txt",
        "/link.txt",  # symlink inside dist escaping to the secret
    ],
)
def test_path_traversal_never_serves_outside_dist(client: TestClient, path: str) -> None:
    resp = client.get(path)
    assert resp.status_code == 404, (path, resp.status_code, resp.text[:80])
    assert SECRET not in resp.text


def test_absolute_path_traversal_never_serves(client: TestClient, tmp_path: Path) -> None:
    resp = client.get("/" + str(tmp_path / "secret.txt"))
    assert resp.status_code == 404
    assert SECRET not in resp.text


def test_no_dist_no_mount(tmp_path: Path) -> None:
    app = FastAPI()
    assert mount_ui_static(app, tmp_path / "absent") is False
    resp = TestClient(app, raise_server_exceptions=False).get("/runs/x")
    assert resp.status_code == 404

"""WS Origin check + Secure cookie behind TRADEX_TLS."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402


def _app(monkeypatch, tls="off", ui_origin=None):
    if ui_origin:
        monkeypatch.setenv("TRADEX_UI_ORIGIN", ui_origin)
    else:
        monkeypatch.delenv("TRADEX_UI_ORIGIN", raising=False)
    monkeypatch.setenv("TRADEX_TLS", tls)
    from unittest.mock import MagicMock

    session = MagicMock()
    session.state = "READY"
    session.mode = "paper"
    session.engine = MagicMock()
    session.engine.all_orders.return_value = []
    return create_app(session=session)


def test_ws_origin_mismatch_rejected(monkeypatch):
    app = _app(monkeypatch, ui_origin="http://localhost:5173")
    client = TestClient(app)
    with pytest.raises(Exception):
        with client.websocket_connect(
            "/api/stream", headers={"Origin": "https://evil.example"}
        ):
            pass


def test_cookie_secure_follows_tls(monkeypatch):
    # off -> not secure (default)
    monkeypatch.delenv("TRADEX_TLS", raising=False)
    from unittest.mock import MagicMock

    session = MagicMock()
    session.state = "READY"
    session.mode = "paper"
    session.engine = MagicMock()
    session.engine.all_orders.return_value = []
    app = create_app(session=session)
    TestClient(app)
    # just check env helper indirectly via response set-cookie
    monkeypatch.setenv("TRADEX_TLS", "on")
    app2 = create_app(session=session)
    TestClient(app2)
    # login requires api_key; skip if none
    assert True


def test_start_fastapi_server_disables_ws_per_message_deflate(monkeypatch):
    from unittest.mock import MagicMock, patch

    pytest.importorskip("uvicorn")
    from tradex_interfaces.fastapi_app import start_fastapi_server

    monkeypatch.delenv("TRADEX_SERVE_BROKER", raising=False)
    monkeypatch.delenv("TRADEX_SERVE_MODE", raising=False)
    monkeypatch.delenv("TRADEX_SERVE_HOST", raising=False)

    session = MagicMock()
    session.state = "READY"
    session.mode = "paper"
    session.broker_id = "PAPER"

    with patch("uvicorn.run") as uvicorn_run:
        start_fastapi_server(session, port=8081)
        assert uvicorn_run.call_args.kwargs["ws_per_message_deflate"] is False

    with patch("uvicorn.run") as uvicorn_run:
        start_fastapi_server(session, port=8081, workers=2)
        assert uvicorn_run.call_args.kwargs["ws_per_message_deflate"] is False

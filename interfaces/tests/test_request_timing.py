"""Every HTTP request leaves one ``tradex.access`` line, so slow routes show up."""

from __future__ import annotations

import logging
import re

import pytest
from fastapi import WebSocket
from starlette.testclient import TestClient
from tradex_interfaces.fastapi_app import create_app


def _access_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "tradex.access"]


def test_each_request_logs_method_path_status_and_duration(caplog) -> None:
    caplog.set_level("INFO", logger="tradex.access")
    TestClient(create_app()).get("/health/live?token=secret")
    (line,) = _access_lines(caplog)
    assert re.fullmatch(r"GET /health/live 200 \d+\.\dms", line)


def test_the_route_template_is_logged_not_the_concrete_path(caplog) -> None:
    app = create_app()

    @app.get("/items/{item_id}")
    def _item(item_id: str) -> str:
        return item_id

    caplog.set_level("INFO", logger="tradex.access")
    client = TestClient(app)
    client.get("/items/abc")
    client.get("/nope%0Aforged")
    template, unmatched = _access_lines(caplog)
    assert template.startswith("GET /items/{item_id} 200 ")
    assert unmatched.startswith("GET /nope%0Aforged 404 "), "a path must not forge log lines"


def test_a_failing_request_is_still_timed(caplog) -> None:
    app = create_app()

    @app.get("/boom")
    def _boom() -> None:
        raise RuntimeError("boom")

    caplog.set_level("INFO", logger="tradex.access")
    with pytest.raises(RuntimeError, match="boom"):
        TestClient(app).get("/boom")
    (line,) = _access_lines(caplog)
    assert line.startswith("GET /boom 500 ")


def test_a_websocket_is_not_logged(caplog) -> None:
    app = create_app()

    @app.websocket("/echo")
    async def _echo(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text("hi")
        await ws.close()

    caplog.set_level(logging.INFO, logger="tradex.access")
    with TestClient(app).websocket_connect("/echo") as ws:
        assert ws.receive_text() == "hi"
    assert _access_lines(caplog) == []

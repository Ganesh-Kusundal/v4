"""``tradex serve`` and ``serve_app``: when strategies are wired, and what refuses the start."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from tradex_interfaces.cli import run_cli


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("TRADEX_RULE_SETS", raising=False)
    monkeypatch.delenv("TRADEX_STRATEGY_IDS", raising=False)


def _serve(*args: str) -> tuple[int, MagicMock]:
    with patch("tradex_runtime.startup.boot", return_value=MagicMock()) as boot, patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server"
    ):
        return run_cli(["serve", *args]), boot


def test_paper_serve_wires_nothing():
    code, boot = _serve("--broker", "paper")
    assert code == 0
    assert boot.call_args.kwargs["wire_strategies"] is False


def test_live_serve_wiring_follows_strategy_ids(monkeypatch):
    assert _serve("--broker", "dhan")[1].call_args.kwargs["wire_strategies"] is False
    monkeypatch.setenv("TRADEX_STRATEGY_IDS", "a")
    assert _serve("--broker", "dhan")[1].call_args.kwargs["wire_strategies"] is True


def test_a_leftover_rule_sets_variable_stops_every_start_with_one_line(monkeypatch, capsys):
    from tradex_domain.errors import SDKError
    from tradex_interfaces.cli import main
    from tradex_runtime.startup import boot

    monkeypatch.setenv("TRADEX_RULE_SETS", "orb-one")
    message = (
        "TRADEX_RULE_SETS is set, but rule sets were removed from this app on "
        "2026-12-26. Unset it to start."
    )
    with pytest.raises(SDKError, match="Unset it to start"):
        boot()
    with patch("tradex_interfaces.fastapi_app.start_fastapi_server") as start:
        assert run_cli(["serve", "--broker", "paper"]) == 1  # real boot
        assert capsys.readouterr().out == f"serve failed: {message}\n"
        assert main(["serve", "--broker", "paper"]) == 1  # the pre-boot
        assert capsys.readouterr().err == f"error: {message}\n"
    start.assert_not_called()


def _serve_app(monkeypatch, mode: str) -> MagicMock:
    from tradex_interfaces import fastapi_app

    monkeypatch.setenv("TRADEX_SERVE_BROKER", "PAPER" if mode == "paper" else "DHAN")
    monkeypatch.setenv("TRADEX_SERVE_MODE", mode)
    with patch("tradex_runtime.startup.boot", return_value=MagicMock()) as boot, patch.object(
        fastapi_app, "price_paper_from_lake"
    ), patch.object(fastapi_app, "create_app"):
        fastapi_app.serve_app()
    return boot


def test_serve_app_wires_strategies_only_for_a_live_session_that_names_them(monkeypatch):
    monkeypatch.setenv("TRADEX_STRATEGY_IDS", "a")
    assert _serve_app(monkeypatch, "paper").call_args.kwargs["wire_strategies"] is False
    assert _serve_app(monkeypatch, "live").call_args.kwargs["wire_strategies"] is True


def test_non_loopback_bind_requires_the_remote_bind_opt_in(monkeypatch):
    """``tradex serve --host 0.0.0.0`` is refused unless explicitly opted in.

    Regression: deploy/compose.yml ran ``--host 0.0.0.0`` with no way past
    ``_require_loopback_bind``, so the container could never boot. The env
    opt-in exists for containers; without it the refusal must stand.
    """
    from tradex_interfaces.fastapi_app import _require_loopback_bind

    monkeypatch.delenv("TRADEX_SERVE_ALLOW_REMOTE_BIND", raising=False)
    with pytest.raises(ValueError, match="non-loopback"):
        _require_loopback_bind("PAPER", "paper", "0.0.0.0")

    monkeypatch.setenv("TRADEX_SERVE_ALLOW_REMOTE_BIND", "1")
    _require_loopback_bind("PAPER", "paper", "0.0.0.0")  # no raise

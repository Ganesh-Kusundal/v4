"""``tradex serve`` and ``serve_app`` wire strategies when the config names rule sets."""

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


def test_paper_serve_without_rule_sets_wires_nothing():
    code, boot = _serve("--broker", "paper")
    assert code == 0
    assert boot.call_args.kwargs["wire_strategies"] is False


def test_paper_serve_with_a_rule_set_wires_strategies(monkeypatch):
    monkeypatch.setenv("TRADEX_RULE_SETS", "orb-one")
    code, boot = _serve("--broker", "paper")
    assert code == 0
    assert boot.call_args.kwargs["wire_strategies"] is True


def test_live_serve_wiring_follows_ids_or_rule_sets(monkeypatch):
    assert _serve("--broker", "dhan")[1].call_args.kwargs["wire_strategies"] is False
    monkeypatch.setenv("TRADEX_STRATEGY_IDS", "a")
    assert _serve("--broker", "dhan")[1].call_args.kwargs["wire_strategies"] is True
    monkeypatch.delenv("TRADEX_STRATEGY_IDS")
    monkeypatch.setenv("TRADEX_RULE_SETS", "orb-one")
    assert _serve("--broker", "dhan")[1].call_args.kwargs["wire_strategies"] is True


def test_a_loader_refusal_stops_a_paper_serve_with_its_message(monkeypatch, capsys):
    for key, value in (("MAX_ORDER_VALUE", "100000"), ("MAX_POSITION_VALUE", "100000"),
                       ("MAX_ORDERS_PER_MINUTE", "10"), ("MAX_DAILY_LOSS", "-1"),
                       ("MAX_DRAWDOWN_PCT", "-1")):  # a complete policy, so boot reaches the loader
        monkeypatch.setenv(f"TRADEX_RISK_{key}", value)
    monkeypatch.setenv("TRADEX_RULE_SETS", "no-such-set")
    with patch("tradex_interfaces.fastapi_app.start_fastapi_server") as start:
        code = run_cli(["serve", "--broker", "paper"])  # real boot, real loader
    assert code == 1
    out = capsys.readouterr().out
    assert "serve failed" in out and "no-such-set" in out
    start.assert_not_called()


def test_main_prints_a_loader_refusal_and_exits_1_without_a_traceback(monkeypatch, capsys):
    from tradex_interfaces.cli import main

    for key, value in (("MAX_ORDER_VALUE", "100000"), ("MAX_POSITION_VALUE", "100000"),
                       ("MAX_ORDERS_PER_MINUTE", "10"), ("MAX_DAILY_LOSS", "-1"),
                       ("MAX_DRAWDOWN_PCT", "-1")):  # a complete policy, so boot reaches the loader
        monkeypatch.setenv(f"TRADEX_RISK_{key}", value)
    monkeypatch.setenv("TRADEX_RULE_SETS", "no-such-set")
    assert main(["health"]) == 1  # the pre-boot every non-lake command runs
    assert "no-such-set" in capsys.readouterr().err


def _serve_app(monkeypatch, mode: str) -> MagicMock:
    from tradex_interfaces import fastapi_app

    monkeypatch.setenv("TRADEX_SERVE_BROKER", "PAPER" if mode == "paper" else "DHAN")
    monkeypatch.setenv("TRADEX_SERVE_MODE", mode)
    with patch("tradex_runtime.startup.boot", return_value=MagicMock()) as boot, patch.object(
        fastapi_app, "price_paper_from_lake"
    ), patch.object(fastapi_app, "create_app"):
        fastapi_app.serve_app()
    return boot


def test_serve_app_wires_strategies_for_rule_sets_in_paper_only_when_named(monkeypatch):
    assert _serve_app(monkeypatch, "paper").call_args.kwargs["wire_strategies"] is False
    monkeypatch.setenv("TRADEX_RULE_SETS", "orb-one")
    assert _serve_app(monkeypatch, "paper").call_args.kwargs["wire_strategies"] is True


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

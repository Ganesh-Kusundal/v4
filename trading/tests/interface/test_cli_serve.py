from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from tradex_domain import BrokerId
from tradex_interfaces.cli import run_cli


def _paper_session() -> MagicMock:
    session = MagicMock()
    session.broker_id = BrokerId.PAPER
    session.mode = "paper"
    session.state = "READY"
    return session


def _live_session() -> MagicMock:
    session = MagicMock()
    session.broker_id = BrokerId.DHAN
    session.mode = "live"
    session.state = "READY"
    return session


def test_serve_forwards_live_host_and_broker() -> None:
    session = _live_session()

    with patch(
        "tradex_runtime.startup.boot",
        return_value=session,
    ) as boot, patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server",
    ) as start:
        result = run_cli(
            [
                "serve",
                "--host",
                "::1",
                "--broker",
                "dhan",
            ]
        )

    assert result == 0
    # A live serve boots through the composition root with the operator's risk
    # policy (AC-10 refuses to boot an incomplete one), not through the
    # TradingSession.live() factory, which cannot carry a policy.
    boot.assert_called_once()
    assert boot.call_args.args[0].broker_id is BrokerId.DHAN
    assert boot.call_args.args[0].live_enabled is True
    assert start.call_args.args[0] is session
    assert start.call_args.kwargs["host"] == "::1"


def test_live_non_loopback_serve_fails_before_session_creation(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with patch(
        "tradex_runtime.session_impl.TradingSession.live",
    ) as live, patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server",
    ) as start:
        result = run_cli(
            [
                "serve",
                "--host",
                "0.0.0.0",
                "--broker",
                "dhan",
            ]
        )

    assert result == 1
    output = capsys.readouterr().out
    assert "DHAN" in output
    assert "0.0.0.0" in output
    assert "loopback" in output.lower()
    live.assert_not_called()
    start.assert_not_called()




def test_paper_workers_refused_before_boot(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("tradex_runtime.startup.boot") as boot, patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server",
    ) as start:
        result = run_cli(
            ["serve", "--broker", "PAPER", "--workers", "3"]
        )
    assert result == 1
    output = capsys.readouterr().out
    assert "--allow-split-brain-workers" in output
    assert "independent" in output.lower()
    boot.assert_not_called()
    start.assert_not_called()


def test_paper_reload_refused_before_boot(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("tradex_runtime.startup.boot") as boot, patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server",
    ) as start:
        result = run_cli(["serve", "--broker", "PAPER", "--reload"])
    assert result == 1
    assert "--allow-split-brain-workers" in capsys.readouterr().out
    boot.assert_not_called()
    start.assert_not_called()


def test_live_workers_refused_before_boot(capsys: pytest.CaptureFixture[str]) -> None:
    # The CLI guard now refuses upfront for ALL modes; the programmatic
    # live refusal in start_fastapi_server remains as the second line.
    with patch("tradex_runtime.startup.boot") as boot, patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server",
    ) as start:
        result = run_cli(
            ["serve", "--broker", "dhan", "--workers", "2"]
        )
    assert result == 1
    assert "--allow-split-brain-workers" in capsys.readouterr().out
    boot.assert_not_called()
    start.assert_not_called()


def test_workers_forwarded_only_with_split_brain_flag() -> None:
    session = _paper_session()
    with patch(
        "tradex_runtime.startup.boot", return_value=session,
    ) as boot, patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server",
    ) as start:
        result = run_cli(
            [
                "serve", "--broker", "PAPER", "--workers", "3", "--reload",
                "--allow-split-brain-workers",
            ]
        )
    assert result == 0
    boot.assert_called_once()
    assert start.call_args.kwargs["workers"] == 3
    assert start.call_args.kwargs["reload"] is True


def test_main_serve_orders_paper_data_auto_boots_only_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tradex_interfaces import cli

    session = _paper_session()
    data_broker = MagicMock()
    monkeypatch.setenv("TRADEX_RISK_MAX_ORDER_VALUE", "1000000")
    monkeypatch.setenv("TRADEX_RISK_MAX_POSITION_VALUE", "1000000")
    monkeypatch.setenv("TRADEX_RISK_MAX_ORDERS_PER_MINUTE", "100")
    monkeypatch.setenv("TRADEX_RISK_MAX_DAILY_LOSS", "1000000")
    monkeypatch.setenv("TRADEX_RISK_MAX_DRAWDOWN_PCT", "0.5")

    with patch(
        "tradex_runtime.startup.boot",
        return_value=session,
    ) as boot, patch(
        "tradex_runtime.live.build_broker_from_env",
        return_value=data_broker,
    ), patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server",
    ) as start:
        result = cli.main(["serve", "--orders", "paper", "--data", "auto"])

    assert result == 0
    boot.assert_called_once()
    assert boot.call_args.kwargs["data_brokers"] == {
        "dhan": data_broker,
        "upstox": data_broker,
    }
    start.assert_called_once()
    assert start.call_args.args[0] is session
    session.stop.assert_called_once()


def test_main_serve_broker_paper_still_preboots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tradex_interfaces import cli

    session = _paper_session()
    monkeypatch.setenv("TRADEX_RISK_MAX_ORDER_VALUE", "1000000")
    monkeypatch.setenv("TRADEX_RISK_MAX_POSITION_VALUE", "1000000")
    monkeypatch.setenv("TRADEX_RISK_MAX_ORDERS_PER_MINUTE", "100")
    monkeypatch.setenv("TRADEX_RISK_MAX_DAILY_LOSS", "1000000")
    monkeypatch.setenv("TRADEX_RISK_MAX_DRAWDOWN_PCT", "0.5")

    with patch(
        "tradex_runtime.startup.boot",
        return_value=session,
    ) as boot, patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server",
    ) as start:
        result = cli.main(["serve", "--broker", "paper"])

    assert result == 0
    boot.assert_called_once()
    # Pre-booted session is passed straight into start_fastapi_server and stopped by main()
    assert boot.call_args.kwargs == {}
    start.assert_called_once()
    assert start.call_args.args[0] is session
    session.stop.assert_called_once()

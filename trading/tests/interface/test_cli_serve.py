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
                "--api-key",
                "secret",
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
                "--api-key",
                "secret",
            ]
        )

    assert result == 1
    output = capsys.readouterr().out
    assert "DHAN" in output
    assert "0.0.0.0" in output
    assert "loopback" in output.lower()
    live.assert_not_called()
    start.assert_not_called()


def test_live_missing_key_fails_before_session_creation(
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
                "127.0.0.1",
                "--broker",
                "dhan",
            ]
        )

    assert result == 1
    output = capsys.readouterr().out
    assert "API key" in output
    live.assert_not_called()
    start.assert_not_called()


# --- F15: split-brain workers -------------------------------------------------
# Each uvicorn worker/reload child boots its OWN session (own paper book,
# own rate limits) while sharing the runtime files and datalake, so orders
# land in different books per worker. Refuse --workers>1/--reload for every
# mode by default; --allow-split-brain-workers is the explicit opt-in.


def test_paper_workers_refused_before_boot(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("tradex_runtime.startup.boot") as boot, patch(
        "tradex_interfaces.fastapi_app.start_fastapi_server",
    ) as start:
        result = run_cli(
            ["serve", "--broker", "PAPER", "--workers", "3", "--api-key", "k"]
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
        result = run_cli(["serve", "--broker", "PAPER", "--reload", "--api-key", "k"])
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
            ["serve", "--broker", "dhan", "--workers", "2", "--api-key", "secret"]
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
                "--api-key", "k", "--allow-split-brain-workers",
            ]
        )
    assert result == 0
    boot.assert_called_once()
    assert start.call_args.kwargs["workers"] == 3
    assert start.call_args.kwargs["reload"] is True

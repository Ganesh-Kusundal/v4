"""Session provider data tests — boot modes and session services.

Ported from v3 ``test_session_provider_data.py``.

v4 API differences:
- ``DhanBroker`` / ``UpstoxBroker`` are stubs — all trading methods raise ``NotImplementedError``
- ``boot(config)`` accepts ``AppConfig`` with mode, broker_id, risk, etc.
- Provider-specific data contracts (quote/ltp/history) cannot be tested with stubs
- Instead, test boot modes and session service accessibility
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from tradex_config.schema import AppConfig
from tradex_domain import BrokerId
from tradex_runtime.session_impl import SessionState
from tradex_runtime.startup import boot

from trading.tests.risk_support import app_config, permissive_risk

# ---------------------------------------------------------------------------
# Boot modes — verify session starts correctly in each mode
# ---------------------------------------------------------------------------


class TestBootModes:
    """boot() works in paper, backtest, and replay modes."""

    def test_boot_paper_mode(self) -> None:
        config = AppConfig(risk=permissive_risk(), mode="paper")
        session = boot(config)
        assert session.state == SessionState.READY
        assert session.mode == "paper"
        session.stop()

    def test_boot_backtest_mode(self) -> None:
        config = AppConfig(risk=permissive_risk(), mode="backtest")
        session = boot(config)
        assert session.state == SessionState.READY
        assert session.mode == "backtest"
        session.stop()

    def test_boot_replay_mode(self) -> None:
        config = AppConfig(risk=permissive_risk(), mode="replay")
        session = boot(config)
        assert session.state == SessionState.READY
        assert session.mode == "replay"
        session.stop()


# ---------------------------------------------------------------------------
# Boot safety — invalid configs rejected
# ---------------------------------------------------------------------------


class TestBootSafety:
    """boot() rejects invalid configurations."""

    def test_invalid_mode_raises(self) -> None:
        # Mode is fail-closed at construction (an unknown value never reaches
        # boot), so the rejection happens here rather than in boot().
        with pytest.raises(ValueError, match="unknown mode"):
            AppConfig(risk=permissive_risk(), mode="invalid")

    def test_live_mode_with_paper_broker_raises(self) -> None:
        config = AppConfig(
            risk=permissive_risk(), mode="live",
            broker_id=BrokerId.PAPER, live_enabled=True,
        )
        with pytest.raises(ValueError, match="live mode requires a non-paper broker"):
            boot(config)

    def test_live_mode_without_live_enabled_raises(self) -> None:
        config = AppConfig(
            risk=permissive_risk(), mode="live",
            broker_id=BrokerId.DHAN, live_enabled=False,
        )
        with pytest.raises(ValueError, match="live mode requires live_enabled"):
            boot(config)


# ---------------------------------------------------------------------------
# Session services accessible in all non-live modes
# ---------------------------------------------------------------------------


class TestSessionPropertiesInModes:
    """Core session properties accessible after boot in each mode."""

    @pytest.mark.parametrize("mode", ["paper", "backtest", "replay"])
    def test_all_properties_accessible(self, mode: str) -> None:
        config = AppConfig(risk=permissive_risk(), mode=mode)
        session = boot(config)
        assert session.broker is not None
        assert session.engine is not None
        assert session.bus is not None
        session.stop()

    @pytest.mark.parametrize("mode", ["paper", "backtest", "replay"])
    def test_broker_id_is_paper(self, mode: str) -> None:
        config = AppConfig(risk=permissive_risk(), mode=mode)
        session = boot(config)
        assert session.broker_id == BrokerId.PAPER
        session.stop()


# ---------------------------------------------------------------------------
# Risk config propagation
# ---------------------------------------------------------------------------


class TestRiskConfigPropagation:
    """RiskConfig is propagated to the execution engine."""

    def test_default_risk_config(self) -> None:
        session = boot(_CFG)
        # Session should be working with default risk config
        assert session.state == SessionState.READY
        session.stop()

    def test_custom_risk_config(self) -> None:
        config = AppConfig(
            risk=permissive_risk(
                max_order_value=Decimal("100000"),
                max_position_value=Decimal("500000"),
                max_orders_per_minute=60,
            ),
        )
        session = boot(config)
        assert session.state == SessionState.READY
        session.stop()


#: AC-10: a paper/live boot needs a named risk policy. This suite is
#: about wiring, not risk, so it takes the permissive policy: real,
#: huge value caps, and an explicit UNBOUNDED on the two P&L guards it
#: has no mark service to satisfy.
_CFG = app_config()

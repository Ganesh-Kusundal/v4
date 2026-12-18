"""Boot must force the fail-closed unknown-value gate in paper/live.

Spec 0002 requires `reject_unknown_market_value` true with no env flag to
relax it. The boot previously passed the config value through (default
False), so an unpriced MARKET order skipped the notional cap live.
Fresh-marks stays config-controlled in paper (sim sessions may have no
mark service by design — see trading/tests/risk_support.py) and is forced
in live at the same call site.
"""

from __future__ import annotations

from tradex_config.schema import AppConfig
from tradex_runtime.startup import boot

from trading.tests.risk_support import permissive_risk


def test_paper_boot_forces_reject_unknown_market_value() -> None:
    cfg = AppConfig(mode="paper", risk=permissive_risk())
    assert cfg.risk.reject_unknown_market_value is False  # the default we override
    session = boot(cfg)
    try:
        risk = session.engine._risk  # type: ignore[attr-defined]
        assert risk._reject_unknown_market_value is True
    finally:
        session.stop()

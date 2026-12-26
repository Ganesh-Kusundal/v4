"""Environment variable loader for AppConfig.

Loads configuration from environment variables with sensible defaults.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from tradex_domain import BrokerId, Mode
from tradex_domain.constants import PAPER_DEFAULT
from tradex_domain.errors import SDKError
from tradex_domain.risk_budget import REQUIRED_RISK_LIMITS, RiskLimits

from tradex_config.schema import (
    AppConfig,
    BrokerConfig,
    ExecutionConfig,
    LoggingConfig,
    MissingRiskLimitError,
    PersistenceConfig,
    RiskConfig,
    default_feed_instruments,
    default_runtime_dir_str,
)

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def _parse_bool(value: str) -> bool:
    """Parse a boolean string (1/true/yes/on → True, 0/false/no/off → False).

    Task 20 item 6: an unrecognised value RAISES instead of returning
    False. These gates are the kill switch, live-enable, fees and log
    format — ``TRADEX_KILL_SWITCH=flase`` must fail the boot loudly, not
    silently leave the kill switch off. Every call site is a boot-time
    ``from_env`` read, so raising here is fail-closed at startup.
    """
    normalized = value.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValueError(
        f"unrecognised boolean value {value!r} "
        "(expected 1/0, true/false, yes/no or on/off)"
    )


#: RiskLimits field -> env var. The one table both loaders read.
_RISK_ENV: dict[str, str] = {
    "max_order_value": "TRADEX_RISK_MAX_ORDER_VALUE",
    "max_position_value": "TRADEX_RISK_MAX_POSITION_VALUE",
    "max_orders_per_minute": "TRADEX_RISK_MAX_ORDERS_PER_MINUTE",
    "max_daily_loss_amt": "TRADEX_RISK_MAX_DAILY_LOSS",
    "max_drawdown_pct": "TRADEX_RISK_MAX_DRAWDOWN_PCT",
}


def _parse_risk_env(env: Mapping[str, str]) -> dict[str, Any]:
    """The single risk-limit parser: only the limits present in *env*.

    No defaults. ``RiskConfig`` (lenient, boot checks later) and
    ``load_risk_limits`` (strict) both read through this.
    """
    return {
        name: (int(v) if name == "max_orders_per_minute" else Decimal(v))
        for name, var in _RISK_ENV.items()
        if (v := env.get(var))
    }


def load_risk_limits(env: Mapping[str, str]) -> RiskLimits:
    """Parse *env* into ``RiskLimits``; refuse if a required limit is absent (C5)."""
    parsed = _parse_risk_env(env)
    missing = [n for n in REQUIRED_RISK_LIMITS if n not in parsed]
    if missing:
        raise MissingRiskLimitError(missing)
    return RiskLimits(**parsed)


class RemovedSettingError(SDKError):
    """The environment still sets a variable whose feature was removed."""


def refuse_removed_settings() -> None:
    """Refuse a leftover ``TRADEX_RULE_SETS``: ignoring it would trade something else."""
    if os.environ.get("TRADEX_RULE_SETS", "").strip():
        raise RemovedSettingError(
            "TRADEX_RULE_SETS is set, but rule sets were removed from this app on "
            "2026-12-26. Unset it to start."
        )


def from_env() -> AppConfig:
    """Load config from environment variables with sensible defaults.

    Environment variables:
    - TRADEX_BROKER: BrokerId (PAPER, DHAN, UPSTOX, REPLAY). An
      unrecognised name raises rather than falling back to paper, so a typo
      cannot quietly point a live session at the simulator.
    - TRADEX_MODE: Execution mode (paper, backtest, replay, live)
    - TRADEX_RUNTIME_DIR: Runtime directory (defaults to the repo-anchored
      ``<repo>/runtime`` shared with the broker layer; see
      ``tradex_domain.paths``)
    - TRADEX_LIVE_ENABLED: Explicit live-trading gate (true/false)
    - TRADEX_LIVE_ORDERS_ENABLED: Whether a live session may submit orders
      (true/false; default false). A live session still boots with the gate
      closed; every submit is refused.
    - TRADEX_PERSISTENCE_PATH: SQLite file for orders and idempotency results
      (unset means in-memory)
    - TRADEX_STRATEGY_IDS: Strategies this session may run, comma separated.
      Surrounding whitespace and empty slots are dropped and duplicates are
      proven once; paper/backtest ignore it.
    - TRADEX_KILL_SWITCH: Kill switch default (true/false)
    - TRADEX_RISK_MAX_ORDER_VALUE: Max order value
    - TRADEX_RISK_MAX_POSITION_VALUE: Max position value
    - TRADEX_RISK_MAX_ORDERS_PER_MINUTE: Max orders per minute
    - TRADEX_FEES_ENABLED: Deduct brokerage/STT/etc from fills (true/false)
    - TRADEX_LOG_LEVEL: Root log level name (DEBUG/INFO/WARNING/ERROR/
      CRITICAL; default INFO). An unrecognised name raises rather than
      falling back, so a typo cannot quietly silence a trading process.
    - TRADEX_LOG_JSON: Emit JSON lines for log aggregation instead of the
      human-readable format (true/false; default false)
    - TRADEX_SLIPPAGE_BPS: Basis-points slippage on fill prices
    - TRADEX_FILL_REFERENCE: Strategy order timing (next_open | signal_close)
    - TRADEX_FEED_INSTRUMENTS: The tape a live session streams, as
      ``EXCHANGE:SYMBOL`` entries separated by commas
      (``NSE:RELIANCE,NSE:TCS``). **Unset means no tape**, which is what paper,
      backtest and replay want and what a live session refuses to start
      without — the platform is not asked to guess what to trade, so nothing
      here is defaulted to an index or a universe. Parsing, trimming and
      de-duplication live in ``schema.parse_feed_instruments``; a malformed
      entry raises rather than being dropped.
    """
    broker_id_str = os.environ.get("TRADEX_BROKER", PAPER_DEFAULT)
    try:
        broker_id = BrokerId(broker_id_str)
    except ValueError as exc:
        raise SDKError(f"invalid TRADEX_BROKER {broker_id_str!r}") from exc

    mode = Mode(os.environ.get("TRADEX_MODE", "paper"))
    runtime_dir = default_runtime_dir_str()
    kill_switch_str = os.environ.get("TRADEX_KILL_SWITCH", "false")
    kill_switch = _parse_bool(kill_switch_str)

    risk = RiskConfig(
        **_parse_risk_env(os.environ),
        reject_unknown_market_value=_parse_bool(
            os.environ.get("TRADEX_RISK_REJECT_UNKNOWN_MARKET_VALUE", "false")
        ),
    )

    slippage_bps_str = os.environ.get("TRADEX_SLIPPAGE_BPS")
    slippage_bps = Decimal(slippage_bps_str) if slippage_bps_str else None
    strategy_ids = tuple(
        dict.fromkeys(
            part.strip()
            for part in os.environ.get("TRADEX_STRATEGY_IDS", "").split(",")
            if part.strip()
        )
    )
    live_enabled = _parse_bool(os.environ.get("TRADEX_LIVE_ENABLED", "false"))
    live_orders_enabled = _parse_bool(
        os.environ.get("TRADEX_LIVE_ORDERS_ENABLED", "false")
    )
    persistence_path = os.environ.get("TRADEX_PERSISTENCE_PATH") or None
    execution = ExecutionConfig(
        fees_enabled=_parse_bool(os.environ.get("TRADEX_FEES_ENABLED", "true")),
        slippage_bps=slippage_bps,
        fill_reference=os.environ.get("TRADEX_FILL_REFERENCE", "next_open"),
        strategy_ids=strategy_ids,
    )

    return AppConfig(
        broker_id=broker_id,
        mode=mode,
        risk=risk,
        runtime_dir=runtime_dir,
        kill_switch_default=kill_switch,
        live_enabled=live_enabled,
        live_orders_enabled=live_orders_enabled,
        persistence=PersistenceConfig(path=persistence_path),
        broker=BrokerConfig(
            name=os.environ.get("TRADEX_BROKER_NAME", "paper"),
            environment=os.environ.get("TRADEX_BROKER_ENVIRONMENT", PAPER_DEFAULT),
        ),
        execution=execution,
        # AC-17 / lane 5c: the structured-logging seam existed with no
        # production call site. boot() applies this, so a run's verbosity and
        # format are operator decisions rather than constants in the code.
        logging=LoggingConfig(
            level=os.environ.get("TRADEX_LOG_LEVEL", "INFO"),
            json_format=_parse_bool(os.environ.get("TRADEX_LOG_JSON", "false")),
        ),
        # The same per-call resolution ``runtime_dir`` uses, passed explicitly
        # for the same reason: this function is where an operator looks to see
        # which variable a setting comes from.
        feed_instruments=default_feed_instruments(),
    )


def default_persistence_path(
    mode: str, broker: str, *, runtime_dir: str | Path | None = None,
) -> Path:
    """The journal path for *mode*/*broker* — a path in every mode (W1A T1).

    Resolves the OPEN-2 signature conflict: the master signature is
    ``(mode, broker)`` but today's path depends on ``config.runtime_dir``;
    ``runtime_dir`` is therefore an optional keyword defaulting to
    :func:`default_runtime_dir_str`, and boot passes ``cfg.runtime_dir``
    explicitly. Live keeps its historical ``live/<broker>.sqlite`` shape.
    """
    base = Path(runtime_dir) if runtime_dir is not None else Path(default_runtime_dir_str())
    return base / str(mode).lower() / f"{str(broker).lower()}.sqlite"


def serve_config(config: AppConfig, *, broker_id: BrokerId, mode: str) -> AppConfig:
    """Apply the serve command's explicit broker/mode to a loaded config.

    A live serve is the operator's deliberate enablement, so it sets the live
    gate and gives the session a durable store when the operator did not name
    one. Paper/backtest never acquire a persistence path here.
    """
    changes: dict[str, Any] = {"broker_id": broker_id, "mode": mode}
    if mode == "live":
        changes["live_enabled"] = True
        if not config.persistence.path:
            changes["persistence"] = PersistenceConfig(
                path=str(
                    Path(config.runtime_dir)
                    / "live"
                    / f"{broker_id.value.lower()}.sqlite"
                )
            )
    return replace(config, **changes)


# ---------------------------------------------------------------------------
# Explicit opt-in env-file loader (ported from v3 runtime/live.py)
# ---------------------------------------------------------------------------

def load_env_file(path: str | Path, *, override: bool = False) -> tuple[str, ...]:
    """Load simple ``KEY=VALUE`` entries into this process only.

    This deliberately does not write files, expand variables, or print values.
    It is an explicit opt-in helper for local smoke commands; ``boot`` never
    discovers or loads credential files implicitly. Existing environment values
    win unless ``override=True`` is requested by the caller.
    """
    loaded: list[str] = []
    for number, raw_line in enumerate(Path(path).read_text().splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise SDKError(f"invalid environment entry at line {number}")
        name, raw_value = (part.strip() for part in line.split("=", 1))
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None:
            raise SDKError(f"invalid environment variable at line {number}")
        value = raw_value
        if raw_value[:1] in {"'", '"'}:
            try:
                parts = shlex.split(raw_value, comments=False, posix=True)
            except ValueError as exc:
                raise SDKError(f"invalid quoted environment value at line {number}") from exc
            if len(parts) != 1:
                raise SDKError(f"invalid environment value at line {number}")
            value = parts[0]
        if override or name not in os.environ:
            os.environ[name] = value
        loaded.append(name)
    return tuple(loaded)


__all__ = [
    "_parse_bool",
    "default_persistence_path",
    "from_env",
    "load_env_file",
    "serve_config",
]

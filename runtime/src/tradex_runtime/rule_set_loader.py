"""Boot-time loader: named rule-set files become strategy instances.

Every refusal is a ``RuleSetRefusal`` (a ``ValueError``, boot's own refusal type)
that names the file, so an operator reads which rule set to fix. Live additionally
requires a passing validation report under the file's content-hashed identity, so
a file edited by hand after validation (new hash, no report) is refused.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from tradex_application.rule_set_files import (
    brain_store_path,
    load_rule_set_file,
)
from tradex_application.rule_set_strategy import build_gated_strategy
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity, Instrument
from tradex_domain.timeframe import interval_seconds
from tradex_market_data.market_provider import SESSION_LAST_1M

from tradex_runtime.bar_rollup import BarRollup

log = logging.getLogger(__name__)


class RuleSetRefusal(ValueError):
    """Boot refused a named rule set; the message names the file and the fix."""


_INTRADAY_TIMEFRAMES = frozenset(
    {Timeframe.M1, Timeframe.M5, Timeframe.M15, Timeframe.M30, Timeframe.H1}
)


def _warn_if_validated_tail_is_unservable(file: Any, timeframe: Timeframe) -> None:
    """Warn when the lake holds 1m bars live's session grid can never emit.

    Live rolls up on ``SESSION_LAST_1M`` (15:14, the strictest venue ceiling),
    while lake days captured from a tail-serving venue carry 15:15-15:29. A
    rule set validated on those minutes trades bars that never arrive live —
    the divergence is a venue ceiling, so this warns rather than refuses.
    """
    if timeframe not in _INTRADAY_TIMEFRAMES:
        return
    try:
        from tradex_market_data.parquet_storage import ParquetStorage
        from tradex_market_data.paths import datalake_root

        store = ParquetStorage(datalake_root())
        end = datetime.now()
        start = end - timedelta(days=45)
        for symbol in file.symbols:
            frame = store.read(
                symbols=[symbol], start=start, end=end, timeframe="1m"
            )
            if frame.empty:
                continue
            times = frame["timestamp"].dt.strftime("%H:%M")
            if (times > SESSION_LAST_1M.strftime("%H:%M")).any():
                log.warning(
                    "rule set %r: lake data for %s contains 1m bars after %s "
                    "that the live session grid never emits; live behaviour "
                    "may diverge from the validated window",
                    file.name, symbol, SESSION_LAST_1M.strftime("%H:%M"),
                )
                return
    except Exception:  # noqa: BLE001 — a lake read must never block boot
        log.debug("servable-tail check skipped for %r", file.name, exc_info=True)


def load_rule_set_strategies(
    names: Sequence[str],
    *,
    feed_instruments: Sequence[Instrument],
    session_risk_fraction: Decimal | None,
    live: bool,
    report_store_path: Path | None = None,
) -> list[Any]:
    """One strategy instance per rule-set file, each reporting its identity as id."""
    # By instrument id, not bare symbol: a rule set is validated on NSE bars, so
    # BSE:RELIANCE on the tape must not stand in for NSE:RELIANCE.
    tape = {i.instrument_id: i for i in feed_instruments}
    claimed: dict[str, str] = {}
    strategies: list[Any] = []
    for name in names:
        try:
            file = load_rule_set_file(name)
        except ValueError as exc:  # RuleSetFileError names the file
            raise RuleSetRefusal(f"rule set {name!r} cannot be loaded: {exc}") from exc
        nse = {s: Equity.of("NSE", s).instrument_id for s in file.symbols}
        outside = [str(iid) for iid in nse.values() if iid not in tape]
        if outside:
            raise RuleSetRefusal(
                f"rule set {name!r} trades {', '.join(outside)}, which "
                "TRADEX_FEED_INSTRUMENTS does not name; add them to the tape"
            )
        for symbol in file.symbols:
            if symbol in claimed:
                raise RuleSetRefusal(
                    f"rule set {name!r} and {claimed[symbol]!r} both trade {symbol}; "
                    "one symbol takes one rule set"
                )
            claimed[symbol] = name
        if session_risk_fraction is None or file.rule_set.risk_fraction != session_risk_fraction:
            raise RuleSetRefusal(
                f"rule set {name!r} sizes with risk_fraction "
                f"{file.rule_set.risk_fraction} but the session is configured with "
                f"{session_risk_fraction}; the file never changes the session's sizing"
            )
        identity = file.identity
        if live:
            _require_passing_report(name, identity, report_store_path)
        timeframe = Timeframe(file.timeframe)
        _warn_if_validated_tail_is_unservable(file, timeframe)
        gated = build_gated_strategy(
            file.rule_set,
            {iid: tape[iid] for iid in nse.values()},
            interval_seconds=interval_seconds(timeframe),
            strategy_id=identity,
        )
        # Every timeframe, 1m included: the roll-up stamps naive IST, which is what
        # makes the 15:00 square-off mean 15:00 IST on UTC-stamped live bars.
        strategies.append(BarRollup(gated.strategy, timeframe))
        log.info("loaded rule set %s as %s", name, identity)
    return strategies


def _require_passing_report(name: str, identity: str, store_path: Path | None) -> None:
    import sqlite3

    from tradex_analytics.validation_report import rehydrate_report
    from tradex_execution.read_only import open_reports_read_only
    from tradex_execution.validation_report_store import ValidationReportStoreError

    path = store_path or brain_store_path()
    refusal = (
        f"live mode requires a passing validation report for rule set {name!r} "
        f"({identity}); validate this exact file first (an edited file is a new identity)"
    )
    # A store that cannot be read is no passing report: refuse with the message,
    # not a traceback. RuleSetRefusal is a ValueError, so ValueError is not caught.
    unreadable = (sqlite3.Error, OSError, TypeError, KeyError, ValidationReportStoreError)
    try:  # read-only: boot never creates or alters the brain store
        store = open_reports_read_only(path, rehydrate_report)
        if store is None:  # no file, or a ledger with no reports yet
            raise RuleSetRefusal(refusal)
        try:
            if not store.is_promotable(identity):
                raise RuleSetRefusal(refusal)
            rows = store.stored_rows(identity)
            log.info("rule set %s passed validation on %s", identity, rows[0].created_at)
        finally:
            store.close()
    except unreadable as exc:
        raise RuleSetRefusal(f"{refusal}; the brain store {path} is unreadable: {exc}") from exc

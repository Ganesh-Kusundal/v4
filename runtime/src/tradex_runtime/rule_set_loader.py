"""Boot-time loader: named rule-set files become strategy instances.

Every refusal is a ``RuleSetRefusal`` (a ``ValueError``, boot's own refusal type)
that names the file, so an operator reads which rule set to fix. Live additionally
requires a passing validation report under the file's content-hashed identity, so
a file edited by hand after validation (new hash, no report) is refused.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime, timedelta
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
from tradex_domain.market import Candle
from tradex_domain.selector import DailyWatchlist, SelectorSpec, rank_intraday_candidates
from tradex_domain.timeframe import interval_seconds
from tradex_domain.timezones import IST_ZONE
from tradex_domain.universe import load_universe
from tradex_market_data.intraday_selector import (
    PriorDayStats,
    _collect_partition_files,
    _parquet_has_kind_column,
    _to_decimal,
    build_candidates_from_bars,
    build_intraday_feature_ctes,
)
from tradex_market_data.market_provider import SESSION_LAST_1M
from tradex_market_data.paths import datalake_root
from tradex_strategy.core.square_off import parse_square_off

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


class _LiveSelectorProvider:
    """Incremental live/paper ``DailyWatchlist`` resolver for selector rule sets."""

    def __init__(self, spec: SelectorSpec, symbols: tuple[str, ...]) -> None:
        self._spec = spec
        self._symbols = symbols
        self._symbol_set = frozenset(symbols)
        self._bars_by_day: dict[date, list[Candle]] = defaultdict(list)
        self._baselines: dict[date, dict[str, PriorDayStats]] = {}
        self._watchlists: dict[date, DailyWatchlist] = {}

    def ingest(self, candle: Candle) -> None:
        if not candle.closed or candle.instrument.symbol not in self._symbol_set:
            return
        ts = candle.timestamp
        if ts.tzinfo is not None:
            ts = ts.astimezone(IST_ZONE).replace(tzinfo=None)
        day = candle.session_date if candle.session_date is not None else ts.date()
        self._bars_by_day[day].append(candle)

    def watchlist(self, day: date) -> frozenset[str]:
        if day not in self._watchlists:
            baseline = self._baseline_for(day)
            bars = self._bars_by_day.get(day, ())
            if not baseline or not bars:
                return frozenset()
            candidates = build_candidates_from_bars(
                bars,
                baseline=baseline,
                day=day,
                scan_time=self._spec.scan_time,
            )
            self._watchlists[day] = rank_intraday_candidates(candidates, self._spec, day=day)
        wl = self._watchlists[day]
        return frozenset(str(Equity.of("NSE", s).instrument_id) for s in wl.picks)

    def _baseline_for(self, day: date) -> dict[str, PriorDayStats]:
        if day in self._baselines:
            return self._baselines[day]
        stats: dict[str, PriorDayStats] = {}
        try:
            import duckdb

            lookback = max(self._spec.vol_lookback_days, self._spec.above_sma_days or 0)
            prev_day = day - timedelta(days=1)
            files = _collect_partition_files(
                datalake_root(), prev_day, prev_day, lookback, self._symbols
            )
            if files:
                file_strs = [str(f) for f in files]
                con = duckdb.connect(":memory:")
                try:
                    con.execute("SET enable_progress_bar = false;")
                    has_kind = _parquet_has_kind_column(con, file_strs[0])
                    escaped = ", ".join("'" + p.replace("'", "''") + "'" for p in file_strs)
                    con.execute(
                        f"CREATE TEMP VIEW ohlcv_raw AS "
                        f"SELECT * FROM read_parquet([{escaped}], union_by_name=true)"
                    )
                    ctes = build_intraday_feature_ctes(
                        scan_time=self._spec.scan_time,
                        vol_lookback_days=self._spec.vol_lookback_days,
                        above_sma_days=self._spec.above_sma_days,
                        source_table="ohlcv_raw",
                        include_kind_filter=has_kind,
                    )
                    vol_lb = max(3, min(60, int(self._spec.vol_lookback_days)))
                    sma_len = (
                        max(5, min(200, int(self._spec.above_sma_days)))
                        if self._spec.above_sma_days is not None
                        else None
                    )
                    sma_expr = (
                        f"avg(day_close) FILTER (WHERE rn_d <= {sma_len})"
                        if sma_len is not None
                        else "NULL::DOUBLE"
                    )
                    sql = f"""
                    {ctes},
                    hist_days AS (
                        SELECT
                            d.symbol,
                            d.dt,
                            d.day_close,
                            s.vol_scan,
                            row_number() OVER (PARTITION BY d.symbol ORDER BY d.dt DESC) AS rn_d
                        FROM daily_ref d
                        LEFT JOIN scan_agg s USING (symbol, dt)
                        WHERE d.dt < ?
                    )
                    SELECT
                        symbol,
                        max(day_close) FILTER (WHERE rn_d = 1) AS prev_close,
                        {sma_expr} AS prev_sma,
                        avg(vol_scan) FILTER (WHERE rn_d <= {vol_lb}) AS avg_scan_vol,
                        count(vol_scan) FILTER (WHERE rn_d <= {vol_lb})::INTEGER AS hist_vol_count
                    FROM hist_days
                    GROUP BY symbol
                    HAVING max(day_close) FILTER (WHERE rn_d = 1) IS NOT NULL
                       AND avg(vol_scan) FILTER (WHERE rn_d <= {vol_lb}) IS NOT NULL
                    """
                    for sym, prev_close, prev_sma, avg_vol, cnt in con.execute(sql, [day]).fetchall():
                        stats[str(sym)] = PriorDayStats(
                            prev_close=_to_decimal(prev_close),
                            prev_sma=_to_decimal(prev_sma) if prev_sma is not None else None,
                            avg_scan_volume=_to_decimal(avg_vol),
                            hist_vol_count=int(cnt),
                        )
                finally:
                    con.close()
        except Exception:  # noqa: BLE001 — lake read must never crash live/paper loop
            log.debug("live selector baseline lookup failed for %s", day, exc_info=True)
        self._baselines[day] = stats
        return stats


class _SelectorBarRollup(BarRollup):
    """``BarRollup`` that feeds closed 1m bars to a live selector provider first."""

    def __init__(
        self, inner: Any, timeframe: Timeframe, selector_provider: _LiveSelectorProvider
    ) -> None:
        super().__init__(inner, timeframe)
        self._selector_provider = selector_provider

    def on_bar(self, context: Any, candle: Candle) -> Any:
        self._selector_provider.ingest(candle)
        return super().on_bar(context, candle)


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
        if file.universe is not None and not file.symbols:
            universe_syms = {e.symbol for e in load_universe(file.universe)}
            nse = {
                s: Equity.of("NSE", s).instrument_id
                for s in sorted(universe_syms)
                if Equity.of("NSE", s).instrument_id in tape
            }
            if not nse:
                raise RuleSetRefusal(
                    f"rule set {name!r} trades universe {file.universe!r}, which has no "
                    "instruments on TRADEX_FEED_INSTRUMENTS; add them to the tape"
                )
        else:
            nse = {s: Equity.of("NSE", s).instrument_id for s in file.symbols}
            outside = [str(iid) for iid in nse.values() if iid not in tape]
            if outside:
                raise RuleSetRefusal(
                    f"rule set {name!r} trades {', '.join(outside)}, which "
                    "TRADEX_FEED_INSTRUMENTS does not name; add them to the tape"
                )
        for symbol in nse:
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
        selector_provider: _LiveSelectorProvider | None = None
        watchlist_fn = None
        scan_time = None
        if file.rule_set.selector is not None:
            selector_provider = _LiveSelectorProvider(file.rule_set.selector, tuple(sorted(nse)))
            watchlist_fn = selector_provider.watchlist
            scan_time = parse_square_off(file.rule_set.selector.scan_time)
        gated = build_gated_strategy(
            file.rule_set,
            {iid: tape[iid] for iid in nse.values()},
            interval_seconds=interval_seconds(timeframe),
            strategy_id=identity,
            watchlist=watchlist_fn,
            scan_time=scan_time,
        )
        # Every timeframe, 1m included: the roll-up stamps naive IST, which is what
        # makes the 15:00 square-off mean 15:00 IST on UTC-stamped live bars.
        if selector_provider is not None:
            strategies.append(_SelectorBarRollup(gated.strategy, timeframe, selector_provider))
        else:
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

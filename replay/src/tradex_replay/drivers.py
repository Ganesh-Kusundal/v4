"""Backtest and replay drivers of the one pipeline (W3A T2/T3/T8).

``run_backtest`` steps a pipeline over historical events and derives the
``BacktestResult`` from pipeline state (the deleted second wiring in
``backtest.py`` did this inline). ``ReplayRun`` owns one replay run scope:
seek is snapshot-plus-fold — a fresh pipeline from the factory, folded
forward to the seek instant. The process-wide replay guard is *not*
handled here (W3D T5, wave 3c).
"""

from __future__ import annotations

import logging
import pickle
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import chain, groupby
from typing import Any

from tradex_analytics.reports import (
    cagr,
    calmar_ratio,
    drawdown_episodes,
    max_drawdown,
    periods_per_year,
    sharpe_ratio,
    total_return,
)
from tradex_analytics.trade_metrics import compute_statistics
from tradex_analytics.validation_report import round_trips_from_fills
from tradex_application.pipeline import Pipeline
from tradex_domain import Candle, Fill, Quote, Signal
from tradex_domain.enums import OrderStatus, Timeframe
from tradex_domain.value_objects import OrderId

from tradex_replay.synthetic_ticks import SyntheticTickGenerator

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """Results from a backtest run (moved from ``backtest.py``, W3A T2)."""

    total_return: float
    sharpe: float
    max_drawdown: float
    num_trades: int
    trades: list[Signal] = field(default_factory=list)
    total_fees: float = 0.0
    equity_curve: list[float] = field(default_factory=list)
    num_rejected: int = 0
    num_unfilled: int = 0
    fills: list[dict[str, Any]] = field(default_factory=list)
    end_positions: list[dict[str, Any]] = field(default_factory=list)
    fill_records: list[Fill] = field(default_factory=list)
    sortino: float = 0.0
    calmar: float = 0.0
    volatility: float = 0.0
    #: Fraction of closed round trips that were profitable, net of fees.
    win_rate: float = 0.0
    #: Ratio of summed net winners to absolute summed net losers across closed
    #: round trips (0 when no loss), net of fees.
    profit_factor: float = 0.0
    #: Average net P&L per closed round trip, net of fees.
    expectancy: float = 0.0
    gross_metrics: tuple[str, ...] = ()
    exposure: float = 0.0
    drawdown_episodes: list[dict] = field(default_factory=list)
    ulcer_index: float = 0.0
    pain_index: float = 0.0
    cost_by_order: dict[str, float] = field(default_factory=dict)


def last_mark_per_timestamp(curve: Sequence[float], stamps: Sequence[Any]) -> list[float]:
    """*curve* with one point per distinct bar time: the last mark at each stamp.

    The engine seeds the curve and then marks once per candle event, so a run
    over N interleaved symbols has N marks per bar time, and a per-bar
    annualisation factor over them scales a Sharpe by about 1/sqrt(N).
    *stamps* are the marked events' timestamps, in order (``len(curve) - 1``).
    One symbol, a length mismatch or a bar without a stamp returns the curve as
    it is, so a single-instrument run is untouched.
    """
    points = list(curve)
    n = len(stamps)
    if len(points) != n + 1 or any(stamp is None for stamp in stamps):
        return points
    last_of_stamp = (i for i in range(n) if i + 1 == n or stamps[i + 1] != stamps[i])
    return [points[0], *(points[i + 1] for i in last_of_stamp)]


def _tick_tape(pipeline: Pipeline, events: Sequence[Any]) -> Iterator[Any]:
    """*events*, with each bar's modelled ticks ahead of the finished bar.

    Unchanged unless the pipeline runs with ``tick_exits``, and for a tape that
    already carries quotes. Bars sharing a minute have their ticks merged by
    time, so no instrument sees a later second before another's earlier one.
    """
    if not pipeline.execution_knobs.tick_exits or any(
        isinstance(e, Quote) for e in events
    ):
        yield from events
        return
    generator = SyntheticTickGenerator(None, method="ohlc")
    for minute, group in groupby(
        events, key=lambda e: e.timestamp if isinstance(e, Candle) else None
    ):
        items = list(group)
        if minute is not None:
            # Every bar has the same four offsets, so a zip is time order.
            yield from chain.from_iterable(
                zip(*(generator.iter_ticks(bar) for bar in items), strict=True)
            )
        yield from items


def run_backtest(
    pipeline: Pipeline,
    strategy: Any,
    data: Sequence[Candle | Quote | Fill],
    *,
    sharpe_frequency: str = "1m",
    store: Any = None,
    manifest: Any = None,
) -> BacktestResult:
    """Run *strategy* over *data* through *pipeline* and derive the result.

    With ``store`` + ``manifest`` (W3A T8): a reusable completed result for
    the manifest hash (spec + lake snapshot + fill model) is returned
    without re-running; otherwise the run is written to the store.
    """
    if store is not None and manifest is not None:
        reusable = store.reusable_result(manifest.manifest_hash)
        if reusable is not None:
            return pickle.loads(store.result_bytes(reusable.run_id))  # noqa: S301

    if strategy not in pipeline.strategy_instances:
        pipeline.register_strategy(strategy)
    version = str(getattr(strategy, "version", "1.0.0"))

    warmup_count = min(int(getattr(data, "warmup_count", 0) or 0), len(data))
    if warmup_count:
        for event in data[:warmup_count]:
            if pipeline.on_handler_error == "abort" and pipeline.pipeline_errors:
                break
            pipeline.step(event, warmup=True)
        pipeline.end_warmup()
    _pre_signals = len(getattr(strategy, "signals", []) or [])

    for event in _tick_tape(pipeline, data[warmup_count:]):
        if pipeline.on_handler_error == "abort" and pipeline.pipeline_errors:
            break
        pipeline.step(event)

    unfilled = pipeline.pending_count()
    protection = pipeline.protection
    if protection is not None:
        for oid in protection.resting_order_ids:
            if not pipeline.pipeline_errors:
                pipeline.engine.cancel(OrderId(value=oid))
            unfilled += 1
    if unfilled and not pipeline.pipeline_errors:
        log.warning(
            "backtest left %d signal(s) unfilled: the run ended before the "
            "bar they must fill against arrived. They are excluded from "
            "num_trades and the equity curve.",
            unfilled,
        )

    pipeline.close()

    if pipeline.pipeline_errors:
        failure = pipeline.pipeline_errors[0]
        log.error(
            "backtest pipeline failed and the run is discarded: %s: %s",
            type(failure).__name__, failure,
        )
        raise failure

    result = _derive_result(
        pipeline, strategy, _pre_signals, version, unfilled, data, sharpe_frequency,
    )

    if store is not None and manifest is not None:
        run = store.create_run(manifest)
        store.start_run(run.run_id)
        store.complete_run(run.run_id, pickle.dumps(result))

    return result


def _derive_result(
    pipeline: Pipeline,
    strategy: Any,
    pre_signals: int,
    version: str,
    unfilled: int,
    data: Sequence[Any],
    sharpe_frequency: str,
) -> BacktestResult:
    engine = pipeline.engine
    cache = pipeline.cache
    recorded_fills = pipeline.recorded_fills
    recorded_fill_objects = pipeline.recorded_fill_objects

    _all_signals = getattr(strategy, "signals", []) or []
    signals = _all_signals[pre_signals:]
    for signal in signals:
        meta = getattr(signal, "metadata", None)
        if isinstance(meta, dict):
            meta.setdefault("strategy_version", version)

    filled_orders = [
        o for o in cache.all_orders() if o.status == OrderStatus.FILLED
    ]
    num_trades = len(filled_orders)
    rejected = max(
        getattr(pipeline.risk_manager, "rejected_count", 0),
        pipeline.rejected_events,
    )
    total_fees = engine.cash_snapshot().total_fees
    end_positions = [
        {
            "instrument_id": str(p.instrument.instrument_id),
            "symbol": p.instrument.symbol,
            "quantity": float(p.quantity.value),
            "avg_price": float(p.avg_price.value),
            "realized_pnl": float(p.realized_pnl.amount),
        }
        for p in sorted(cache.all_positions(), key=lambda p: str(p.instrument.instrument_id))
        if p.quantity.value != Decimal("0")
    ]

    equity_curve = [float(v) for v in pipeline.equity_curve_dec]
    # Sharpe-type figures annualise per bar, so they read one mark per bar time.
    warmup = int(getattr(data, "warmup_count", 0) or 0)
    candle_times = [e.timestamp for e in data[warmup:] if isinstance(e, Candle)]
    stamped = last_mark_per_timestamp(equity_curve, candle_times)
    returns: list[float] = []
    for i in range(1, len(stamped)):
        prev = stamped[i - 1]
        returns.append((stamped[i] - prev) / prev if prev != 0.0 else 0.0)

    frequency = sharpe_frequency
    if frequency == "1m" and data:
        try:
            first = data[0]
            if hasattr(first, "timeframe"):
                tf = getattr(first, "timeframe", None)
                if tf is not None:
                    mapping = {
                        Timeframe.D1: "daily",
                        Timeframe.M1: "1m",
                        Timeframe.M5: "5m",
                        Timeframe.M15: "15m",
                        Timeframe.H1: "hour",
                        Timeframe.M30: "30m",
                        Timeframe.W1: "weekly",
                    }
                    inferred = mapping.get(tf)  # type: ignore[arg-type]
                    if inferred is not None and inferred != "1m":
                        frequency = inferred
        except Exception:
            pass

    periods = periods_per_year(frequency)
    if returns:
        mean_r = sum(returns) / len(returns)
        if len(returns) > 1:
            var_r = sum((r - mean_r) ** 2 for r in returns) / (len(returns) - 1)
            volatility = (var_r ** 0.5) * (periods ** 0.5)
        else:
            volatility = 0.0
    else:
        volatility = 0.0
    days = (
        (candle_times[-1] - candle_times[0]).total_seconds() / 86400.0
        if len(candle_times) >= 2
        and candle_times[0] is not None
        and candle_times[-1] is not None
        else 0.0
    )
    total_ret = total_return(equity_curve)
    run_max_dd = max_drawdown(equity_curve)
    run_cagr = cagr(total_ret, days)
    calmar = calmar_ratio(run_cagr, run_max_dd) or 0.0
    stats = compute_statistics(
        round_trips_from_fills(recorded_fills, cost_by_order=pipeline.cost_by_order),
        equity_curve=stamped,
        frequency=frequency,
    )

    if equity_curve and all(value > 0 for value in equity_curve):
        _dd = drawdown_episodes(equity_curve)
        dd_episodes = _dd["episodes"]
        ulcer_index = _dd["ulcer_index"]
        pain_index = _dd["pain_index"]
    else:
        dd_episodes = []
        ulcer_index = 0.0
        pain_index = 0.0

    return BacktestResult(
        total_return=total_ret,
        sharpe=sharpe_ratio(returns, frequency=frequency),
        max_drawdown=run_max_dd,
        num_trades=num_trades,
        trades=signals,
        total_fees=float(total_fees),
        equity_curve=equity_curve,
        num_rejected=rejected,
        num_unfilled=unfilled,
        fills=sorted(recorded_fills, key=lambda f: f["time"]),
        fill_records=sorted(recorded_fill_objects, key=lambda f: f.timestamp),
        end_positions=end_positions,
        sortino=float(stats.sortino),
        calmar=calmar,
        volatility=volatility,
        win_rate=stats.win_rate,
        profit_factor=stats.profit_factor,
        expectancy=float(stats.expectancy),
        exposure=stats.exposure,
        drawdown_episodes=dd_episodes,
        ulcer_index=ulcer_index,
        pain_index=pain_index,
        cost_by_order={k: float(v) for k, v in pipeline.cost_by_order.items()},
    )


class ReplayRun:
    """One replay run scope over a pipeline (W3A T3).

    Transport-free: the caller supplies a pipeline factory and the event
    tape. ``seek(ts)`` restores the factory snapshot (a fresh pipeline)
    and folds events forward to *ts*. The injected process-wide replay
    guard stays with ``runtime/replay_controller.py`` until W3D removes
    it in 3c — this class neither acquires nor releases it.
    """

    def __init__(
        self,
        run_id: str,
        *,
        pipeline_factory: Callable[[], Pipeline],
        events: Sequence[Any],
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.run_id = run_id
        self._factory = pipeline_factory
        event_list = list(events)
        self._warmup_count = min(
            max(int(getattr(events, "warmup_count", 0) or 0), 0),
            len(event_list),
        )
        self._sleep = sleep
        self.pipeline: Pipeline = pipeline_factory()
        self._events = event_list[:self._warmup_count] + list(
            _tick_tape(self.pipeline, event_list[self._warmup_count:])
        )
        self.cursor: int = 0
        self.paused: bool = False
        self.speed: float = 1.0

    def _check_abort(self) -> None:
        """Honor the pipeline's error policy (match ``run_backtest``):
        ``"abort"`` stops the run and re-raises the first pipeline error;
        ``"count_and_continue"`` keeps stepping (error already recorded
        and counted by the pipeline handler)."""
        if (
            self.pipeline.on_handler_error == "abort"
            and self.pipeline.pipeline_errors
        ):
            raise self.pipeline.pipeline_errors[0]

    def _step_current(self) -> None:
        is_warmup = self.cursor < self._warmup_count
        self.pipeline.step(self._events[self.cursor], warmup=is_warmup)
        self.cursor += 1
        self._check_abort()
        if is_warmup and self.cursor == self._warmup_count:
            self.pipeline.end_warmup()

    def play(self) -> None:
        """Step from the cursor to the end of the tape (unless paused).

        An ``"abort"`` pipeline stops at the first pipeline error and
        re-raises it (cursor left just past the failing event; the caller
        owns teardown/seek)."""
        self.paused = False
        while self.cursor < len(self._events):
            if self.paused:
                return
            self._step_current()
            if self._sleep is not None and self.cursor < len(self._events):
                self._sleep(1.0 / self.speed)

    def pause(self) -> None:
        self.paused = True

    def set_speed(self, x: float) -> None:
        if x <= 0:
            raise ValueError(f"speed must be positive (got {x!r})")
        self.speed = float(x)

    def step(self) -> bool:
        """Advance one event. Returns False at the end of the tape."""
        if self.cursor >= len(self._events):
            return False
        self._step_current()
        return True

    def seek(self, ts: datetime) -> None:
        """Restore the construction snapshot and fold forward to *ts*."""
        self.pipeline.close()
        self.pipeline = self._factory()
        self.cursor = 0
        self.paused = False
        while self.cursor < len(self._events):
            event_ts = getattr(self._events[self.cursor], "timestamp", None)
            if event_ts is not None and event_ts > ts:
                break
            self._step_current()


__all__ = ["BacktestResult", "ReplayRun", "last_mark_per_timestamp", "run_backtest"]

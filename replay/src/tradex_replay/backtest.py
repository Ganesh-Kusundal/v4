"""Backtest engine — a thin caller of the backtest driver (W3A T2).

The second wiring (bus/cache/engines/protection calls) that lived here was
deleted in wave 3b: ``run`` builds the one pipeline through
``tradex_application.build_pipeline`` and steps it via
``tradex_replay.drivers.run_backtest``. Kept: the public constructor
surface, ``_resolve_sizer`` (AC-5), the ADV/volume provider builders, and
``_mark_to_market`` (perf-suite surface). ``FakeClock`` is deleted (T4):
``SimClock`` is the deterministic clock.
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from tradex_domain import Candle, Fill, Quote
from tradex_domain.clocks import SimClock
from tradex_domain.constants import DEFAULT_INITIAL_CAPITAL
from tradex_domain.value_objects import Money, Price
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import (
    DEFAULT_STOP_GAP_BPS,
    EXECUTION_POLICIES,
    SimulatedFillSource,
)
from tradex_execution.mark_to_market import MarkToMarketService
from tradex_execution.slippage import SlippageModel
from tradex_market_data.corporate_actions import CorporateActionStore
from tradex_strategy.core.protocols import Strategy
from tradex_strategy.core.sizing import DEFAULT_MAX_ORDER_VALUE, PositionSizer

from tradex_replay.drivers import BacktestResult

log = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_BACKTEST_RISK_FRACTION",
    "BacktestEngine",
    "BacktestResult",
    "adv_provider_from_candles",
]

DEFAULT_BACKTEST_RISK_FRACTION: Final = Decimal("0.01")


def _candles_timestamp_index(
    candles_by_id: dict[Any, list],
) -> dict[Any, list[datetime] | None]:
    """Per-instrument timestamp lists for bisect lookups, ``None`` if unsorted.

    A series earns an index only when its timestamps are non-decreasing;
    anything else maps to ``None`` and callers fall back to the original
    linear scan, preserving scan semantics on unsorted input. Built once
    per run from the grouped candles (data order), this is the construction
    point at which the time-ordered invariant the lookups assume is checked.
    """
    index: dict[Any, list[datetime] | None] = {}
    for iid, bars in candles_by_id.items():
        times = [b.timestamp for b in bars]
        ordered = all(times[i] <= times[i + 1] for i in range(len(times) - 1))
        index[iid] = times if ordered else None
    return index


#: Entries a provider's timestamp cache may hold (one per instrument).
#: FIFO-evicted, oldest inserted first — the run path uses one or two
#: instruments, so this only bounds a long-lived public provider's memory
#: (each entry holds a strong ref to its candle list, by design, below).
_PROVIDER_CACHE_LIMIT: Final = 8

#: (bars list, length, probe fingerprint, sorted timestamps or None).
_ProviderCacheEntry = tuple[list, int, tuple[tuple[int, datetime, Any], ...], list[datetime] | None]


def _provider_probes(bars: list) -> tuple[tuple[int, datetime, Any], ...]:
    """Fingerprint probes at the first/middle/last bar: (index, ts, volume)."""
    if not bars:
        return ()
    indices = sorted({0, len(bars) // 2, len(bars) - 1})
    return tuple((i, bars[i].timestamp, bars[i].volume.value) for i in indices)


def _provider_times(
    cache: dict[Any, _ProviderCacheEntry],
    candles_by_id: dict[Any, list],
    iid: Any,
) -> tuple[list, list[datetime] | None]:
    """Cached timestamps for one provider series, ``None`` when unsorted.

    A cache hit requires ALL of: the same list object (identity — a
    different list of the same length always rebuilds; the entry holds a
    strong ref to its list so identity can never be spoofed by a recycled
    ``id()``), the same length, and matching first/mid/last
    ``(timestamp, volume)`` probes. Appends, replacements at a probe point,
    and whole-list swaps therefore rebuild; a mutation that keeps the same
    list and length while avoiding every probe position goes undetected —
    see the immutability contract on the provider builders below.
    """
    bars = candles_by_id.get(iid, [])
    probes = _provider_probes(bars)
    cached = cache.get(iid)
    if (
        cached is not None
        and cached[0] is bars
        and cached[1] == len(bars)
        and cached[2] == probes
    ):
        return bars, cached[3]
    times = [b.timestamp for b in bars]
    ordered = all(times[i] <= times[i + 1] for i in range(len(times) - 1))
    resolved = times if ordered else None
    if iid not in cache and len(cache) >= _PROVIDER_CACHE_LIMIT:
        cache.pop(next(iter(cache)))
    cache[iid] = (bars, len(bars), probes, resolved)
    return bars, resolved


def adv_provider_from_candles(
    candles_by_id: dict[Any, list], lookback: int = 20
) -> Callable[[Any, datetime | None], Decimal]:
    """Build an ADV provider for :class:`MarketImpactSlippageModel`.

    Returns ``(instrument, timestamp) -> Decimal`` giving the mean per-bar
    volume over the last *lookback* bars up to *timestamp* (the whole series
    when *timestamp* is ``None``). The result is a liquidity proxy in the run's
    own timeframe, so ``quantity / adv`` in the impact model reads as a fraction
    of a typical bar's volume. Pass the returned callable as
    ``MarketImpactSlippageModel(adv_provider=...)`` to ``BacktestEngine``.

    Candles are treated as an immutable snapshot for the provider's
    lifetime; identity keying plus first/mid/last ``(timestamp, volume)``
    probes guard common replacements (a different list object, a length
    change, or a mutation at a probe point all rebuild the index). A
    same-list, same-length mutation that avoids every probe position is
    the documented residual and goes undetected.
    """
    cache: dict[Any, _ProviderCacheEntry] = {}

    def provider(instrument: Any, timestamp: datetime | None) -> Decimal:
        iid = getattr(instrument, "instrument_id", instrument)
        bars, times = _provider_times(cache, candles_by_id, iid)
        if times is None:
            # Unsorted fallback: the original filter-everything scan.
            if timestamp is not None:
                bars = [b for b in bars if b.timestamp <= timestamp]
            window = bars[-lookback:] if lookback > 0 else bars
        else:
            hi = len(bars) if timestamp is None else bisect_right(times, timestamp)
            if lookback > 0:
                window = bars[max(0, hi - lookback):hi]
            else:
                window = bars[:hi]
        if not window:
            return Decimal("0")
        total = sum((Decimal(str(b.volume.value)) for b in window), Decimal("0"))
        return total / Decimal(len(window))

    return provider


def _bar_volume_provider(
    candles_by_id: dict[Any, list],
) -> Callable[[Any, datetime | None], Decimal]:
    """Build a ``(instrument, timestamp) -> Decimal`` traded-volume lookup.

    Returns the volume of the bar at or before *timestamp* (the bar an order
    fills against), or the last known bar when *timestamp* is ``None``. Used as
    the liquidity cap for P0.2 volume-capped partial fills.

    Candles are treated as an immutable snapshot for the provider's
    lifetime; identity keying plus first/mid/last ``(timestamp, volume)``
    probes guard common replacements (a different list object, a length
    change, or a mutation at a probe point all rebuild the index). A
    same-list, same-length mutation that avoids every probe position is
    the documented residual and goes undetected.
    """

    cache: dict[Any, _ProviderCacheEntry] = {}

    def provider(instrument: Any, timestamp: datetime | None) -> Decimal:
        iid = getattr(instrument, "instrument_id", instrument)
        bars, times = _provider_times(cache, candles_by_id, iid)
        if not bars:
            return Decimal("0")
        if timestamp is None:
            return Decimal(str(bars[-1].volume.value))
        if times is not None:
            idx = bisect_right(times, timestamp) - 1
            return Decimal(str(bars[idx].volume.value)) if idx >= 0 else Decimal("0")
        chosen = None
        for bar in bars:
            if bar.timestamp <= timestamp:
                chosen = bar
            else:
                break
        return Decimal(str(chosen.volume.value)) if chosen is not None else Decimal("0")

    return provider

class BacktestEngine:
    """Thin caller of the backtest driver (W3A T2 shim).

    The second wiring that used to live in ``run()`` (its own bus, cache,
    engines, protective-exit calls and remainder loop) is deleted: ``run``
    builds the one pipeline via ``build_pipeline`` and steps it through
    :func:`tradex_replay.drivers.run_backtest`. This class remains only
    because callers outside W3A construct it (routes, agent tools, tests);
    INT deletes it at the last use (brief §5).
    """

    def __init__(
        self,
        fill_source: Any | None = None,
        clock: Any | None = None,
        fee_calculator: FeeCalculator | None = None,
        slippage_model: SlippageModel | None = None,
        corporate_actions: CorporateActionStore | None = None,
        risk_manager: Any | None = None,
        initial_capital: Decimal | float | str = DEFAULT_INITIAL_CAPITAL,
        sharpe_frequency: str = "1m",
        stop_gap_bps: Decimal | float | str = DEFAULT_STOP_GAP_BPS,
        execution_policy: str = "stress",
        sizer: PositionSizer | None = None,
        max_order_value: Decimal | float | str = DEFAULT_MAX_ORDER_VALUE,
        risk_fraction: Decimal | float | str | None = DEFAULT_BACKTEST_RISK_FRACTION,
        engine: Any = None,
        partial_fills: bool = False,
        max_fill_fraction: Decimal | float | str = Decimal("0.2"),
        latency_bars: int = 0,
        journal: Any = None,
        result_store: Any = None,
        experiment_manifest: Any = None,
        strict_brackets: bool = False,
        tick_exits: bool = False,
    ) -> None:
        """Fees are mandatory through the pipeline (wave-3 ruling): a caller
        that passes no ``fee_calculator`` gets the schedule calculator.
        ``engine=`` (an injected whole ExecutionEngine) is dropped — one
        construction site is ``build_pipeline`` (brief §3.1 row 15)."""
        if engine is not None:
            raise ValueError(
                "BacktestEngine(engine=...) was dropped in W3A: the pipeline "
                "is built by tradex_application.build_pipeline. Pass "
                "journal= to supply the run-scoped event store instead."
            )
        self._fill_source = fill_source
        self._clock: Any = clock or SimClock()
        self._fee_calculator = fee_calculator
        self._slippage_model = slippage_model
        self._corporate_actions = corporate_actions
        self._risk_manager = risk_manager
        self._initial_capital = Decimal(str(initial_capital))
        self._sharpe_frequency = sharpe_frequency
        gap_bps = Decimal(str(stop_gap_bps))
        if gap_bps < 0:
            raise ValueError(
                f"stop_gap_bps must not be negative (got {stop_gap_bps!r}); a stop "
                "may not fill better than the price it was stopped at"
            )
        self._stop_gap_bps = gap_bps
        if execution_policy not in EXECUTION_POLICIES:
            raise ValueError(
                f"execution_policy must be one of {sorted(EXECUTION_POLICIES)} "
                f"(got {execution_policy!r})"
            )
        self._execution_policy = execution_policy
        self._sizer = sizer
        self._max_order_value = Decimal(str(max_order_value))
        self._risk_fraction = None if risk_fraction is None else Decimal(str(risk_fraction))
        self._partial_fills = partial_fills
        self._max_fill_fraction = Decimal(str(max_fill_fraction))
        if not (Decimal("0") < self._max_fill_fraction <= Decimal("1")):
            raise ValueError(
                "max_fill_fraction must be in (0, 1] (got "
                f"{max_fill_fraction!r})"
            )
        if latency_bars < 0:
            raise ValueError(f"latency_bars must be >= 0, got {latency_bars!r}")
        self._latency_bars = latency_bars
        self._journal = journal
        self._result_store = result_store
        self._experiment_manifest = experiment_manifest
        self._strict_brackets = strict_brackets
        self._tick_exits = tick_exits

    def _resolve_sizer(
        self, cash_source: Callable[[], Decimal | None] | None = None,
    ) -> PositionSizer:
        """The sizer this run sizes every signal with (AC-5).

        ``cash_source`` is the run's own cash ledger: a buy is cut to what it
        can pay for, so a run on less than ``max_order_value`` (or one that has
        lost money) still trades instead of having every buy rejected.
        """
        if self._sizer is not None:
            return self._sizer
        return PositionSizer(
            max_order_value=self._max_order_value,
            risk_fraction=self._risk_fraction,
            equity=self._initial_capital,
            fallback_notional=self._max_order_value,
            label="backtest",
            cash_source=cash_source,
        )

    def submit(self, request: Any) -> Any:
        """REMOVED — this was a second order door, and it skipped every gate."""
        raise NotImplementedError(
            "BacktestEngine.submit was removed: it dispatched straight to the "
            "fill source, bypassing risk, idempotency, the kill switch and the "
            "cash floor. Route orders through ExecutionEngine.submit "
            "(tradex_domain.protocols.OrderCommandPort), which run() already "
            "does for both the next_open queue and the recording-only bridge."
        )

    def run(self, strategy: Strategy, data: list[Candle | Quote | Fill]) -> BacktestResult:
        """Run a backtest through the one pipeline (see drivers.run_backtest)."""
        from tradex_analytics.runtime import AnalyticsRuntime
        from tradex_application.pipeline import (
            ExecutionKnobs,
            Guards,
            ListEventSource,
            build_pipeline,
        )
        from tradex_domain.plan import PlanSpec
        from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
        from tradex_domain.strategy import StrategySpec
        from tradex_execution.recovery import InMemoryEventStore

        from tradex_replay.drivers import run_backtest

        candles_by_id: dict[Any, list] = {}
        for event in data:
            if isinstance(event, Candle):
                candles_by_id.setdefault(event.instrument.instrument_id, []).append(event)

        if self._fill_source is not None:
            fill_source = self._fill_source
        else:
            fill_source = SimulatedFillSource(
                slippage_model=self._slippage_model,
                max_fill_fraction=(
                    self._max_fill_fraction if self._partial_fills else Decimal("1")
                ),
                volume_provider=(
                    _bar_volume_provider(candles_by_id) if self._partial_fills else None
                ),
            )

        limits = RiskLimits(
            max_order_value=UNBOUNDED,
            max_position_value=UNBOUNDED,
            max_orders_per_minute=-1,
            max_daily_loss_amt=UNBOUNDED,
            max_drawdown_pct=UNBOUNDED,
        )
        plan = PlanSpec(
            universe=tuple(sorted(str(k) for k in candles_by_id)),
            screen=None,
            scan=None,
            strategy=StrategySpec(id=str(getattr(strategy, "strategy_id", "strategy"))),
            risk=limits,
            sizing={},
            fill_model="simulated",
        )
        # The sizer is built before the pipeline it reads cash from.
        ledger: list[Any] = []
        pipeline = build_pipeline(
            plan=plan,
            source=ListEventSource(list(data)),
            order_events=ListEventSource([]),
            clock=self._clock,
            fill_source=fill_source,
            journal=self._journal if self._journal is not None else InMemoryEventStore(),
            limits=limits,
            guards=Guards.memory(),
            on_handler_error="abort",
            opening_cash=Money(amount=self._initial_capital),
            cash_source=None,
            fees=self._fee_calculator or FeeCalculator(),
            metrics=None,
            bus_threading="plain",
            corporate_actions=self._corporate_actions,
            execution=ExecutionKnobs(
                fill_reference="next_open",
                fill_delay_bars=self._latency_bars,
                stop_gap_bps=self._stop_gap_bps,
                execution_policy=self._execution_policy,
                partial_fills=self._partial_fills,
                strict_brackets=self._strict_brackets,
                tick_exits=self._tick_exits,
            ),
            sizer=self._resolve_sizer(
                lambda: ledger[0].engine.cash_snapshot().cash if ledger else None
            ),
            risk_manager=self._risk_manager,
            allow_short=True,
            analytics=AnalyticsRuntime(),
        )
        ledger.append(pipeline)
        return run_backtest(
            pipeline,
            strategy,
            data,
            sharpe_frequency=self._sharpe_frequency,
            store=self._result_store,
            manifest=self._experiment_manifest,
        )

    @staticmethod
    def _mark_to_market(
        positions: dict,
        candles_by_id: dict,
        as_of: datetime | None,
        timestamp_index: dict[Any, list[datetime] | None] | None = None,
    ) -> Decimal:
        """Sum position qty * latest close known at *as_of* across open positions.

        Point-in-time: only candles with ``timestamp <= as_of`` are used, so a
        position is never marked at a close from the future. Untimestamped
        (legacy) signals pass ``as_of=None`` and fall back to the full series.
        ``timestamp_index`` (see :func:`_candles_timestamp_index`) turns the
        per-bar scan into a bisect; absent, stale-length, or unsorted (``None``
        per instrument) indexes fall back to the scan, unchanged.
        Positions are the shared-model ``Position`` objects.

        Both long and short positions are marked: long positions contribute
        ``qty * close`` (positive), short positions contribute
        ``qty * close`` (negative, since qty is negative) — so the MTM
        correctly reflects the mark-to-market P&L of short holdings.

        Instruments without candles contribute 0 MTM (intentional — no mark
        available); such positions are held at cost until a candle arrives.
        """
        mtm = Decimal("0")
        for inst_id, pos in positions.items():
            qty = pos.quantity.value
            if qty == Decimal("0"):
                continue
            inst_candles = candles_by_id.get(inst_id, [])
            if not inst_candles:
                continue
            if as_of is not None:
                times = (
                    timestamp_index.get(inst_id) if timestamp_index is not None else None
                )
                if times is not None and len(times) == len(inst_candles):
                    idx = bisect_right(times, as_of)
                    if idx == 0:
                        continue
                    last_close = inst_candles[idx - 1].ohlc.close.value
                else:
                    known = [c for c in inst_candles if c.timestamp <= as_of]
                    if not known:
                        continue
                    last_close = known[-1].ohlc.close.value
            else:
                last_close = inst_candles[-1].ohlc.close.value
            if not isinstance(last_close, Decimal):
                last_close = Decimal(str(last_close))
            quote = Quote(
                instrument=pos.instrument,
                ltp=Price(value=last_close),
                timestamp=as_of or inst_candles[-1].timestamp,
            )
            selected = MarkToMarketService.select_mark(pos, quote)
            mark = selected[0].value if selected is not None else last_close
            mtm += qty * mark
        return mtm

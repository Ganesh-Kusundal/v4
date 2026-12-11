"""Backtest engine — runs strategies against historical data."""

from __future__ import annotations

import logging
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, cast

from tradex_analytics.reports import (
    drawdown_episodes,
    max_drawdown,
    periods_per_year,
    sharpe_ratio,
    total_return,
)
from tradex_analytics.trade_metrics import compute_statistics
from tradex_analytics.validation_report import round_trips_from_fills
from tradex_domain import Candle, Clock, Fill, Quote, Signal
from tradex_domain.constants import DEFAULT_INITIAL_CAPITAL
from tradex_domain.correlation_id import mint_correlation_id
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, Timeframe
from tradex_domain.events import (
    ErrorOccurred,
    OrderFilled,
    OrderPlaced,
    OrderRejected,
)
from tradex_domain.execution import OrderRequest
from tradex_domain.protective import stop_hit, target_hit
from tradex_domain.utils import q2
from tradex_domain.value_objects import CorrelationId, Money, OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import FillSource, SimulatedFillSource
from tradex_execution.mark_to_market import MarkToMarketService
from tradex_execution.position_accountant import PositionAccountant
from tradex_execution.slippage import SlippageModel
from tradex_execution.trading_cache import TradingCache
from tradex_market_data.corporate_actions import CorporateActionStore
from tradex_reactive.bus import ReactiveBus
from tradex_strategy.core.brackets import is_valid_bracket, protective_request
from tradex_strategy.core.engine import ReactiveStrategyEngine
from tradex_strategy.core.protocols import Strategy
from tradex_strategy.core.sizing import DEFAULT_MAX_ORDER_VALUE, PositionSizer

log = logging.getLogger(__name__)

#: Adverse fill beyond a triggered stop, in basis points (AC-19). **This is a
#: stated assumption, not a measurement.** 25 bps (0.25%) is the conservative
#: end of what an intraday stop-market on a liquid NSE equity actually slips
#: when a sharp move triggers it — several ticks, more on a thin name. It is
#: deliberately not zero: a stop honoured at exactly its own price is an
#: optimism no venue grants, and a strategy whose edge survives only because its
#: stop is always filled precisely has been measured on a fiction.
#:
#: It is a *floor* on realism, not a replacement for the bar — see
#: :func:`_stop_gap_price`, which bounds the gap by the bar's own adverse
#: extreme so a modelled gap can never invent a loss the market did not print,
#: and (just as important) can never beat a fill the market *did* print.
DEFAULT_STOP_GAP_BPS: Final = Decimal("25")

#: A fill price must stay positive: a zero- or negative-priced fill silently
#: corrupts every downstream P&L number and is refused by the fill model.
_MIN_FILL_PRICE: Final = Decimal("0.01")

#: Fraction of the run's opening capital one trade may risk, used **only** when
#: the caller wires no sizer of its own (AC-5). **A stated default, not a spec
#: value** — the spec fixes the sizing formula and not the fraction, and the same
#: 1% convention appears in the tradex-platform account wiring. It only ever
#: applies where the risk denominator is knowable at all (a declared stop *and* a
#: lot size); everywhere else the sizer takes the configured notional and says
#: so in the log. Pass ``sizer=`` for anything load bearing.
DEFAULT_BACKTEST_RISK_FRACTION: Final = Decimal("0.01")


@dataclass(slots=True)
class _OpenBracket:
    """Engine-managed protective exit for one open entry fill.

    ``stop``/``target`` are the *current* protective levels (a trailing stop
    mutates ``stop`` as the market moves). ``trailing_jump`` is the trail
    distance when the strategy declared one; ``high_water``/``low_water`` track
    the favourable extreme reached since entry so the stop can ratchet.
    """

    instrument: Any
    side: OrderSide
    quantity: Quantity
    stop: float
    target: float | None
    trailing_jump: float | None = None
    high_water: float = 0.0
    low_water: float = 0.0


def _stop_gap_price(
    kind: str,
    entry_side: OrderSide,
    level: float,
    bar_low: float,
    bar_high: float,
    gap_bps: Decimal = DEFAULT_STOP_GAP_BPS,
) -> float:
    """Price a triggered protective leg actually fills at (AC-19).

    *gap_bps* is in the same unit as :data:`DEFAULT_STOP_GAP_BPS` — basis
    points — so the public knob and the arithmetic cannot drift apart.

    **The stop is a stop-*market***: the instant a print is through the level the
    order is live, and the fill is the next price actually available — which is
    worse than the level whenever the bar moved through it. The old model
    returned the level itself, so a long stopped at 1,000.00 filled at 1,000.00
    on a bar that printed 980.00: a loss the market would not have allowed, and
    invisible because the number has the same shape as the right one.

    Two terms, and the **worse** one wins:

    * the bar's own adverse extreme — the best price the venue could possibly
      have given, so a bar that genuinely gapped through reports what it
      printed rather than a modelled approximation of it. This is arithmetic,
      not a modelling choice, so it always applies;
    * the adverse gap, ``level * (1 -/+ gap)`` — the slippage past the trigger,
      which ``gap`` controls. A zero gap is still sound (the bar bound alone
      cannot beat the stop) and is what the negative controls switch off; a
      *negative* gap would be a request to fill better than the stop, and
      ``BacktestEngine`` refuses it at construction.

    The second term is what the first is for. A gap model with no bar bound
    manufactures losses on bars that merely traded through the level; a bar
    bound with no gap model is the defect AC-19 removes.

    **A take-profit is a limit order and does not gap** — the venue fills it at
    the limit or better whenever the bar reaches the level — so ``kind ==
    "target"`` returns the level untouched. When both legs pierce one bar the
    caller's stop-first convention still decides which leg this prices.
    """
    if kind != "stop":
        return level
    gap = Decimal(str(gap_bps)) / Decimal("10000")
    level_d = Decimal(str(level))
    if entry_side is OrderSide.BUY:
        # Long: the exit sells, so the adverse direction is down.
        adverse = min(level_d * (Decimal(1) - gap), Decimal(str(bar_low)))
    else:
        # Short: the exit buys back, so the adverse direction is up.
        adverse = max(level_d * (Decimal(1) + gap), Decimal(str(bar_high)))
    return float(max(adverse, _MIN_FILL_PRICE))


#: ``stress``: a triggered stop fills at the worse of the modelled gap and the bar's
#: worst print (adverse by design, not a claim about the venue). ``ohlc``: raw-price
#: execution from the bar alone: a stop gapped through fills at the open, otherwise at
#: its level less the named gap; a limit target fills at its level or the open if better.
EXECUTION_POLICIES: Final = frozenset({"stress", "ohlc"})


def _protective_fill_price(
    policy: str,
    kind: str,
    entry_side: OrderSide,
    level: float,
    candle: Candle,
    gap_bps: Decimal,
) -> float:
    """Price a triggered protective leg under the declared execution *policy*."""
    low = float(candle.ohlc.low.value)
    high = float(candle.ohlc.high.value)
    if policy == "stress":
        return _stop_gap_price(kind, entry_side, level, low, high, gap_bps)
    open_ = float(candle.ohlc.open.value)
    long = entry_side is OrderSide.BUY
    if kind == "stop":
        if (long and open_ <= level) or (not long and open_ >= level):
            return open_  # gapped through: the first price available
        gap = float(gap_bps) / 10_000.0
        slipped = level * (1 - gap) if long else level * (1 + gap)
        return max(slipped, low) if long else min(slipped, high)
    # target: a limit, filled at its level or at the open when that is better
    if (long and open_ >= level) or (not long and open_ <= level):
        return open_
    return level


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


def _protective_trigger(
    candle: Candle,
    side: OrderSide,
    stop: float,
    target: float | None,
) -> tuple[str | None, float | None]:
    """Return ``(kind, level)`` when the candle pierces a declared leg.

    ``level`` is the declared level the bar reached, **not** the price the leg
    fills at — a triggered stop is a stop-market and fills past its own level
    (AC-19). Price it with :func:`_stop_gap_price`.

    Stop is tested before target when both pierce on one bar — the same
    pessimistic convention as ``BracketBreakoutStrategy._exit_for_bar``.

    *target* may be ``None`` (a trailing-only protection with no take-profit),
    in which case only the stop is tested.
    """
    stop_hit_result = stop_hit(candle, Price(value=Decimal(str(stop))), side)
    if target is None:
        return ("stop", stop) if stop_hit_result else (None, None)
    target_hit_result = target_hit(candle, Price(value=Decimal(str(target))), side)
    if not stop_hit_result and not target_hit_result:
        return (None, None)
    if stop_hit_result:
        return ("stop", stop)
    return ("target", target)


def _parse_ex_date(value: str) -> date:
    """Parse a corporate-action ISO ex-date string to a ``date``."""
    return date.fromisoformat(value)


def _action_identity(action: Any) -> str:
    """Stable identity for an action: ex-date + type + amount + ratio.

    Two distinct actions sharing one ex-date (e.g. a dividend and a split on
    the same day) must be applied separately, so the once-per-run dedup key
    is never the bare ex-date string.
    """
    return f"{action.ex_date}|{action.action_type}|{action.amount}|{action.ratio}"


class FakeClock:
    """Deterministic clock — start at a fixed instant, advance per bar.

    Useful for backtesting where deterministic time progression is needed.
    """

    def __init__(self, start: datetime | None = None) -> None:
        """Initialize fake clock.

        Parameters
        ----------
        start : datetime | None
            Starting datetime. Defaults to current UTC time.
        """
        self._now = start or datetime.now(UTC)

    def now(self) -> datetime:
        """Return current time."""
        return self._now

    def set(self, instant: datetime) -> None:
        """Jump to an absolute instant (e.g. the bar under evaluation)."""
        self._now = instant

    def advance(self, delta: timedelta) -> None:
        """Advance clock by a timedelta.

        Parameters
        ----------
        delta : timedelta
            Amount to advance.
        """
        self._now += delta


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """Results from a backtest run."""

    total_return: float
    sharpe: float
    max_drawdown: float
    #: Signals emitted by the strategy — INCLUDING any the risk manager
    #: rejected and any with no bar to fill at (a signal for an instrument
    #: that never appears in the data never trades). Metrics are computed
    #: solely from ``equity_curve`` (which only moves on actual fills), so
    #: return/sharpe/drawdown are unaffected by rejected or unmatched
    #: signals; use ``num_rejected`` to see how many the risk gate
    #: suppressed.
    num_trades: int
    #: Emitted signals (see ``num_trades``) — the full audit trail, not a
    #: list of executed fills.
    trades: list[Signal] = field(default_factory=list)
    total_fees: float = 0.0
    equity_curve: list[float] = field(default_factory=list)
    #: Signals whose orders failed the configured risk manager and were
    #: skipped (no fill, no P&L) — the backtest mirror of OrderRejected.
    num_rejected: int = 0
    #: Signals the run could not fill because the bar they must fill against
    #: never arrived — a signal on the final bar, or on a quote after the last
    #: candle. Reported rather than filled at a price that did not exist when
    #: the strategy decided (AC-1). They stay in ``trades``: the signal was
    #: emitted, it simply had no bar to trade on.
    num_unfilled: int = 0
    #: Executed fills recorded by the pipeline (the ``OrderFilled`` events the
    #: execution engine applied to the position book and the cash ledger).
    #: Unlike ``trades`` these carry real fill prices/timestamps; chart markers
    #: should plot THESE. Rejections appear
    #: here with ``rejected=True`` and price 0 so a UI can render them as
    #: error markers without consulting ``num_rejected`` arithmetic.
    fills: list[dict[str, Any]] = field(default_factory=list)
    #: The position book the run ended on, one dict per instrument that is
    #: still open, carrying ``instrument_id``, ``symbol``, ``quantity``,
    #: ``avg_price`` and ``realized_pnl``. Reported because a corporate action
    #: is otherwise invisible in a run's output: the only evidence a 2:1 split
    #: had been applied was the equity curve moving, which looks identical to a
    #: gain (AC-19). A reader comparing two runs — a split run against the same
    #: series already split by hand — needs the *position*, not just the money.
    #: Flat positions are omitted; a run that closed out reports ``[]``.
    end_positions: list[dict[str, Any]] = field(default_factory=list)
    #: The same executed fills as :attr:`fills`, but as the ``Fill`` objects
    #: the execution engine actually booked, with ``Decimal`` price and
    #: quantity intact. :attr:`fills` is a chart and report surface: its
    #: ``price`` and ``qty`` are ``float``, so a parity assertion built on it
    #: compares a rounded copy rather than what the book was debited. This is
    #: what ``round_trip_trades`` consumes.
    fill_records: list[Fill] = field(default_factory=list)
    # --- P1.4: richer, canonical metrics (all derived from the equity curve and
    # round trips; zero when the run has no trades). Additive with defaults, so
    # existing callers and the parity/golden tests are unaffected.
    #: Annualised downside-risk-adjusted return (Sortino).
    sortino: float = 0.0
    #: Annualised return divided by the worst peak-to-trough loss (Calmar).
    calmar: float = 0.0
    #: Annualised standard deviation of per-bar returns.
    volatility: float = 0.0
    #: Fraction of closed round trips that were profitable, GROSS OF FEES: the
    #: round trips are rebuilt from fills, which carry no per-order cost, so a
    #: trip that loses money after fees can still count as a win.
    win_rate: float = 0.0
    #: Gross profit over gross loss across closed round trips (0 when no loss),
    #: GROSS OF FEES (see ``win_rate``).
    profit_factor: float = 0.0
    #: Average P&L per closed round trip, GROSS OF FEES (see ``win_rate``); the
    #: fees are in ``total_fees`` and the equity curve, not in this figure.
    expectancy: float = 0.0
    #: Names of the fields above that are gross of fees. Net versions are not
    #: implemented yet; a consumer must not present these as net.
    gross_metrics: tuple[str, ...] = ("win_rate", "profit_factor", "expectancy")
    #: Fraction of the entry-to-exit span spent holding a position.
    exposure: float = 0.0
    # --- Risk x-ray: drawdown episodes from the equity curve (not just the
    # scalar max_drawdown). Each episode is {peak_index, trough_index,
    # recovery_index, max_depth, duration, recovered}; ulcer_index is the RMS
    # drawdown, pain_index the mean drawdown.
    drawdown_episodes: list[dict] = field(default_factory=list)
    ulcer_index: float = 0.0
    pain_index: float = 0.0


class BacktestEngine:
    """Runs strategies against historical data."""

    def __init__(
        self,
        fill_source: Any | None = None,  # fill sources vary
        clock: Clock | None = None,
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
        engine: ExecutionEngine | None = None,
        partial_fills: bool = False,
        max_fill_fraction: Decimal | float | str = Decimal("0.2"),
        latency_bars: int = 0,
    ) -> None:
        """Initialize backtest engine.

        Args:
            fill_source: Optional fill source for simulating fills
            clock: Optional FakeClock for deterministic time progression
            fee_calculator: Optional FeeCalculator; when provided, fees are
                deducted from cash on each fill and surfaced in BacktestResult.
            slippage_model: Optional slippage model; when provided, the fill
                price is worsened by the model on each trade (BUY pays more,
                SELL receives less). Defaults to no slippage.
            corporate_actions: Optional ``CorporateActionStore``; when
                provided, SPLIT/BONUS/DIVIDEND actions whose ex-date falls on
                or before a fill bar are applied to the open position at that
                point — point-in-time, once each, through the same shared
                accounting math as ``PositionAccountant`` (parity review area
                #4: corporate actions modeled consistently across modes).
            stop_gap_bps: Adverse fill beyond a triggered stop, in basis
                points. See :data:`DEFAULT_STOP_GAP_BPS` for the default and why
                it is not zero. ``0`` drops the slippage term and leaves the
                bar bound — which is arithmetic, not a choice, and can never
                beat the stop. A **negative** value would fill better than the
                stop and raises ``ValueError``.

        sizer:
            The ``PositionSizer`` that turns every signal in this run into an
            order size (AC-5). It is handed to **both** paths a strategy can
            emit on — the ``next_open`` queue and the recording-only bridge
            below — because two implementations of "signal -> quantity" is the
            parity break AC-5 exists to prevent, and the bridge's used to be
            ``abs(signal.strength)``. Leave it ``None`` and the run builds one
            from the two sizing arguments below.
        max_order_value, risk_fraction:
            The sizing policy for the sizer this run builds when none was
            handed in: a per-order notional ceiling (the same
            ``DEFAULT_MAX_ORDER_VALUE`` every unwired engine falls back to) and
            the fraction of *equity* one trade may lose. Equity is the run's
            **opening** capital, deliberately: sizing a research run against the
            balance its own P&L has produced is a feedback loop, so the same
            series would give a different answer for the same signals depending
            on how long the run was. Live sizing reads the account per signal
            instead (``equity_source``), which is the right behaviour for a
            session and the wrong one for a backtest.

        Note: fees are charged on the *applied* fill — a SELL larger than the
        open position is capped at the position, so the fee matches the
        actual (capped) quantity, and a SELL with no position to close pays
        no fee.

        risk_manager:
            Optional shared ``RiskManager`` (the same class the reactive
            ``ExecutionEngine`` uses). When provided, each signal's order is
            risk-checked at the fill candle's open — the same request the
            ``next_open`` reactive bridge submits — and a rejected order is
            skipped entirely (no fill, no P&L), mirroring OrderRejected in
            paper/live (parity review area #1/#4: risk decisions consistent
            across modes). ``max_position_value`` binds to the backtest's own
            open positions when the manager has no explicit provider; the
            orders-per-minute window is evaluated at the fill timestamp for
            determinism. Defaults to None (no risk gate — historical behavior).

            Dedicate the manager to this engine: ``run()`` binds its
            positions provider and resets its rate window, so concurrent
            runs sharing one manager would race on the provider binding, and
            its rate-limit state belongs to the backtest, not live order flow.
        """
        self._fill_source = fill_source
        self._clock: Any = clock or FakeClock()
        self._fee_calculator = fee_calculator
        self._slippage_model = slippage_model
        self._corporate_actions = corporate_actions
        self._risk_manager = risk_manager
        self._engine = engine
        self._initial_capital = Decimal(str(initial_capital))
        self._sharpe_frequency = sharpe_frequency
        gap_bps = Decimal(str(stop_gap_bps))
        if gap_bps < 0:
            # A negative gap is a request to fill a stop BETTER than its own
            # level — the exact optimism AC-19 removes, and unlike
            # ``fees=False`` it has no honest reading, so it is refused rather
            # than clamped. Zero stays legal: the bar bound still applies, so
            # the model can never beat the stop, which is what the negative
            # controls rely on.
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
        # P0.2: opt-in volume-capped partial fills. A MARKET order fills at most
        # ``max_fill_fraction`` of the reference bar's traded volume per submit;
        # the unfilled remainder is re-submitted at each following bar's open.
        self._partial_fills = partial_fills
        self._max_fill_fraction = Decimal(str(max_fill_fraction))
        if not (Decimal("0") < self._max_fill_fraction <= Decimal("1")):
            raise ValueError(
                "max_fill_fraction must be in (0, 1] (got "
                f"{max_fill_fraction!r})"
            )
        # P1.5: extra bars a next_open order waits before filling (order
        # latency). 0 keeps the next-bar fill; N re-prices at the N-th later
        # bar's open. Re-pricing is the engine's flush bar, so no separate
        # handling is needed here.
        if latency_bars < 0:
            raise ValueError(f"latency_bars must be >= 0, got {latency_bars!r}")
        self._latency_bars = latency_bars

    def _resolve_sizer(self) -> PositionSizer:
        """The sizer this run sizes every signal with (AC-5).

        The one it was given, or one built from the run's own policy. Built once
        per ``run`` and handed to *both* emission paths, so a signal that
        ``ReactiveStrategyEngine`` claims and a signal the recording-only bridge
        carries are sized by the same object — which is the whole of the parity
        claim. A signal the sizer cannot size is dropped with an ERROR and no
        order is published, on either path.
        """
        if self._sizer is not None:
            return self._sizer
        return PositionSizer(
            max_order_value=self._max_order_value,
            risk_fraction=self._risk_fraction,
            equity=self._initial_capital,
            fallback_notional=self._max_order_value,
            label="backtest",
        )

    def submit(self, request: Any) -> Any:
        """REMOVED — this was a second order door, and it skipped every gate.

        It called ``self._fill_source.submit(request)`` directly, which bypasses
        :meth:`~tradex_execution.engine.ExecutionEngine.submit` and with it the
        kill switch, the risk manager, the idempotency guard, the durable event
        log and the cash floor. A strategy wired to this method would have
        placed orders that the engine's book never recorded.

        It had **zero callers** — not in ``run()`` (which routes through
        ``engine.submit``), not in any package, not in any test — so removing it
        is a deletion, not a migration. The one door is
        :class:`~tradex_domain.protocols.OrderCommandPort`.
        """
        raise NotImplementedError(
            "BacktestEngine.submit was removed: it dispatched straight to the "
            "fill source, bypassing risk, idempotency, the kill switch and the "
            "cash floor. Route orders through ExecutionEngine.submit "
            "(tradex_domain.protocols.OrderCommandPort), which run() already "
            "does for both the next_open queue and the recording-only bridge."
        )

    def run(self, strategy: Strategy, data: list[Candle | Quote | Fill]) -> BacktestResult:
        """Run a backtest.

        Feed data events to the strategy, then compute real P&L from the
        emitted signals.

        **The fill rule, and it is the only one (AC-1).** A signal decided on
        bar N fills at bar N+1's *open* — whichever of the two paths carries
        it: the ``next_open`` queue in ``ReactiveStrategyEngine`` (a strategy
        that RETURNS its signal) or the recording-only bridge below (a
        strategy that only appends to ``strategy.signals``). The two paths used
        to disagree — the queue was flushed against the *last* candle of the
        run and the bridge filled at the *signal bar's own close* — so which
        path a signal took silently decided whether the strategy looked good.

        A signal whose next bar never arrives (the final bar of the run, or a
        quote after the last candle) has no price the strategy could have known
        when it decided, so it is NOT filled: it is counted in
        ``BacktestResult.num_unfilled`` and logged, and the run reports the
        count. Nothing is flushed against the last candle.

        **Cash is one ledger and one operation (AC-2).** The opening capital is
        handed to the ``ExecutionEngine`` (``cash=``), so its ``require_debit``
        proves affordability *before* a position is booked and then applies
        booking, notional and fee as a single sequence that cannot half-apply.
        Nothing on the bus moves money: the ``OrderFilled`` subscriber below
        only records. An overdraft therefore propagates out of this method
        instead of being absorbed by the bus's subscriber isolation, which is
        what made a too-big order produce a flattering equity curve with no
        error anywhere.

        **A protective exit does not fill at its own level (AC-19).** A triggered
        stop is a stop-*market*: it fills at the worse of the modelled gap past
        the trigger (``stop_gap_bps``) and the worst price the triggering bar
        printed — see :func:`_stop_gap_price`. A take-profit is a limit order
        and does not gap. Filling a stop exactly at its price is an optimism no
        venue grants, and it is invisible because the number it changes has the
        same shape as the number that was already right.

        **A corporate action is applied to the lot that held it (AC-19).** A
        split or dividend with an ex-date inside the window is applied at the
        first bar on or after it — so a split landing *between* two bars and one
        landing *on* a bar boundary take the same path. An action is applied
        only to lots that existed at its ex-date, and a split re-bases an open
        protective bracket's levels and size along with the position. Both
        halves matter: a re-based position next to an un-re-based stop exits at
        roughly twice the traded price, and a re-based lot that never held a
        pre-split share is a phantom gain. ``end_positions`` reports the
        resulting position so a run's corporate-action handling is visible
        rather than inferred from the equity curve.

        **Every signal is sized by the run's sizer (AC-5).** One
        ``PositionSizer`` — the one handed in, or one built from
        ``max_order_value`` / ``risk_fraction`` / ``initial_capital`` — sizes both
        the ``next_open`` queue and the recording-only bridge, so the two ways a
        strategy emits a signal cannot be sized by two different rules. A signal
        the sizer cannot size publishes nothing on either path and says why in
        the log; nothing here reads ``Signal.strength``, which is signal quality
        and was the order quantity.

        Args:
            strategy: Strategy instance
            data: List of events (Candle, Quote, Fill)
        Returns:
            BacktestResult with performance metrics

        Raises:
            ValueError: A fill the run's capital cannot pay for, or any other
                failure the order pipeline raised — re-raised out of the bus
                rather than swallowed, because every number this method returns
                is one an operator is about to trust.
        """
        initial_capital = self._initial_capital

        # Snapshot signals already on the strategy (e.g. a strategy object
        # reused from a prior ReplayEngine run) so this run only counts the
        # signals it emits itself — never pre-existing ones (parity area #5).
        _pre_signals = len(getattr(strategy, "signals", []) or [])

        # --- Unified reactive pipeline (same as live/replay/paper) -----------
        # Backtest is now a *bus driver*: it publishes historical events onto a
        # ReactiveBus; the strategy (via ReactiveStrategyEngine, next_open) sizes
        # its signal and hands the order to ExecutionEngine.submit() at the next
        # bar's open; the SAME ExecutionEngine + PositionAccountant + FeeCalculator
        # + RiskManager that live uses processes the order (AC-22: `submit()` is
        # the only door to the venue — the bus carries market data in and
        # observations out, never an order). Fills/risk/fees/positions are
        # therefore computed by one code path in every mode (parity review
        # CRITICAL-1). Backtest-specific reporting (cash ledger, point-in-time
        # MTM, sharpe/drawdown) is derived from PositionAccountant + CashLedger
        # state after the stream completes.
        bus = ReactiveBus()
        cache = TradingCache()
        position_manager = PositionAccountant(cache)
        # Collect candles per instrument_id up front: point-in-time MTM below and
        # the P0.2 volume cap both read it, and the fill source is built before
        # the stream is consumed.
        candles_by_id: dict[Any, list] = {}
        for event in data:
            if isinstance(event, Candle):
                candles_by_id.setdefault(event.instrument.instrument_id, []).append(event)
        # Built once here (the construction point above): per-instrument
        # timestamp lists for the per-bar MTM bisect, ``None`` per instrument
        # whose bars are not time-ordered (scan fallback preserves semantics).
        mtm_timestamp_index = _candles_timestamp_index(candles_by_id)
        # ``self._fill_source`` is deliberately ``Any`` (fill sources vary). The
        # original ``self._fill_source or SimulatedFillSource(...)`` was ``Any``
        # only because the left operand was; with a supplied source the value
        # is that source, and otherwise a fresh SimulatedFillSource. The engine
        # wants a ``FillSource``; both branches satisfy it at runtime, but mypy
        # cannot collapse the ``Any | SimulatedFillSource`` union on its own, so
        # the whole expression is narrowed once here. A bare annotation is not
        # enough (the ``Any`` member survives it). Runtime is unchanged — same
        # object, same construction, same pass-through.
        #
        # P0.2: with partial_fills on, the default source caps each fill at a
        # fraction of the reference bar's volume; the remainder chase below
        # re-submits the rest at each following bar's open.
        default_source = SimulatedFillSource(
            slippage_model=self._slippage_model,
            max_fill_fraction=(
                self._max_fill_fraction if self._partial_fills else Decimal("1")
            ),
            volume_provider=(
                _bar_volume_provider(candles_by_id) if self._partial_fills else None
            ),
        )
        fill_source = cast(FillSource, self._fill_source or default_source)
        engine = self._engine or ExecutionEngine(
            bus,
            fill_source,
            risk_manager=self._risk_manager,
            cache=cache,
            fee_calculator=self._fee_calculator,
            # THE cash ledger. Handing the engine the opening balance arms its
            # `require_debit` floor, which runs BEFORE a position is booked and
            # then applies booking + notional + fee as one non-failing
            # sequence (AC-2). Without `cash=` the engine holds no ledger at
            # all, the floor never runs, and an unaffordable order books a
            # position the run cannot pay for.
            #
            # The floor follows the risk manager: with one, an overdraft is a
            # run-ending error; without one, the historical no-gate mode keeps
            # its unlimited buying power.
            cash=initial_capital,
            allow_negative_cash=self._risk_manager is None,
        )

        # Brokerage is capped per ORDER, not per fill, and the engine already
        # keeps that accrual (`_brokerage_accrued`) against the same calculator,
        # so the backtest keeps no second copy of it.
        recorded_fills: list[dict[str, Any]] = []
        recorded_fill_objects: list[Fill] = []

        # Corporate-action cash effects (split basis restatement, dividend
        # credit) move the engine's ledger, which is both the affordability
        # floor and what the equity curve reports — so the gate reads the same
        # balance the run reports. `restore_cash` is the public setter; it
        # takes the pair because `cash_snapshot` is the only reader.
        def _apply_cash_delta(delta: Decimal) -> None:
            snapshot = engine.cash_snapshot()
            engine.restore_cash(snapshot.cash + Decimal(str(delta)), snapshot.total_fees)

        # Protective levels are a property of the ORDER, and a fill only carries
        # its order_id — so the legs are indexed as orders are placed and read
        # back when their fills arrive. `OrderPlaced` is published before the
        # `OrderFilled` of the same submit, so the entry is always there first.
        order_legs: dict[str, tuple[float | None, float | None, float | None]] = {}
        # FIFO lots per instrument (Task 20 item 1): keying by instrument
        # alone meant a second bracketed entry overwrote the first lot's
        # stop/target and qty, erasing its protection entirely.
        active_brackets: dict[Any, list[_OpenBracket]] = {}
        protective_seq = 0
        #: Bar each instrument's current lot was opened on, so a corporate
        #: action is applied only to the lots that existed at its ex-date.
        lot_opened_at: dict[Any, datetime] = {}
        #: P0.2 remainder chase: unfilled quantity left by a volume-capped
        #: fill, re-submitted at each following bar's open until filled.
        resting_orders: dict[str, dict[str, Any]] = {}
        #: Protective exits awaiting their outcome, keyed by correlation id
        #: (Finding 11).  A triggered lot is registered here *before*
        #: submit and shrinks only when a fill confirms quantity; a
        #: rejection or a zero-fill ACK restores it whole.  The correlation
        #: id is the join key because it is minted per exit and stamped on
        #: the order, the fill and the rejection alike.
        pending_protective: dict[str, dict[str, Any]] = {}

        def _legs_of(
            order: Any,
        ) -> tuple[float | None, float | None, float | None]:
            stop = getattr(order, "stop_loss_price", None)
            target = getattr(order, "target_price", None)
            trailing = getattr(order, "trailing_jump", None)
            return (
                float(stop.value) if stop is not None else None,
                float(target.value) if target is not None else None,
                float(trailing.value) if trailing is not None else None,
            )

        def _on_placed(ev: OrderPlaced) -> None:
            # Index the order's legs — except a protective exit's: those now
            # describe the lot being exited, not a new position, and
            # registering a bracket from the exit fill would resurrect the
            # lot just settled (Finding 11).  The exit's levels ride the
            # record through the pending registry instead.
            if getattr(ev.order, "tag", None) == "backtest-protective-exit":
                return
            order_legs[ev.order.order_id.value] = _legs_of(ev.order)

        bus.of_type(OrderPlaced).subscribe(_on_placed)

        def _register_bracket(
            f: Any,
            stop: float | None,
            target: float | None,
            trailing: float | None,
        ) -> None:
            entry = float(f.price.value)
            # A trailing-only protection carries no initial stop: seed one at
            # entry ∓ jump so the ratchet has a level to move from.
            if stop is None and trailing is not None:
                stop = (
                    entry - trailing
                    if f.side is OrderSide.BUY
                    else entry + trailing
                )
            if stop is None:
                return
            if target is not None:
                stop_p = Price(value=Decimal(str(stop)))
                target_p = Price(value=Decimal(str(target)))
                if not is_valid_bracket(f.side, f.price, stop_p, target_p):
                    return
            active_brackets.setdefault(
                f.instrument.instrument_id, []
            ).append(_OpenBracket(
                instrument=f.instrument,
                side=f.side,
                quantity=f.quantity,
                stop=stop,
                target=target,
                trailing_jump=trailing,
                high_water=entry,
                low_water=entry,
            ))

        def _rebase_bracket(inst_id: Any, ratio: Decimal) -> None:
            """Re-scale an open bracket's legs and size by a split/bonus ratio.

            A split re-bases the *position* (qty x ratio, avg / ratio) and the
            declared stop and target are prices in the same pre-split scale, so
            they must be re-based with it. Leaving them alone is worse than not
            applying the split at all: the position is 20 shares at 500.00 while
            the bracket still says *stop 950.00, sell 10*, so the next bar — in
            a market trading at 500.00 — "pierces" the stop and the run sells at
            950.00, a fill 90% above the market, on half the position (AC-19).

            The trailing distance and the high/low water marks are prices in the
            same pre-split scale, so they re-base by the same ratio; leaving the
            trail unscaled would make the stop jump on the next bar.
            """
            lots = active_brackets.get(inst_id)
            if not lots or ratio <= 0:
                return
            r = float(ratio)
            active_brackets[inst_id] = [
                _OpenBracket(
                    instrument=bracket.instrument,
                    side=bracket.side,
                    quantity=Quantity(
                        value=bracket.quantity.value * ratio
                    ),
                    stop=bracket.stop / r,
                    target=None if bracket.target is None else bracket.target / r,
                    trailing_jump=(
                        None if bracket.trailing_jump is None
                        else bracket.trailing_jump / r
                    ),
                    high_water=bracket.high_water / r,
                    low_water=bracket.low_water / r,
                )
                for bracket in lots
            ]

        def _pending_key(correlation_id: Any) -> str | None:
            return (
                str(correlation_id.value)
                if correlation_id is not None
                else None
            )

        def _protective_legs_for_fill(
            order_id: str, correlation_id: Any = None
        ) -> tuple[float | None, float | None, float | None] | None:
            """Bracket levels still owed by this fill's pending exit, if any.

            Joins on correlation id first — the fill settles synchronously
            inside submit, before the receipt's order id is known to the
            registry — then on order id for later subscribers.
            """
            key = _pending_key(correlation_id)
            if key is not None and key in pending_protective:
                rec = pending_protective[key]
                return (rec["stop"], rec["target"], rec["trailing_jump"])
            for rec in pending_protective.values():
                if rec["order_id"] is not None and rec["order_id"] == order_id:
                    return (rec["stop"], rec["target"], rec["trailing_jump"])
            return None

        def _pending_exit_field(f: Any, field: str, default: Any) -> Any:
            key = _pending_key(getattr(f, "correlation_id", None))
            rec = pending_protective.get(key) if key is not None else None
            if rec is None:
                for cand in pending_protective.values():
                    if cand["order_id"] is not None and cand["order_id"] == f.order_id.value:
                        rec = cand
                        break
            return rec[field] if rec is not None and field in rec else default

        def _settle_protective_fill(f: Any) -> None:
            """Shrink the pending lot by this fill's confirmed quantity.

            Runs on every fill; only a fill whose correlation id matches a
            pending protective exit settles, and only by ``f.quantity`` —
            the executed amount, never the requested amount.  A partial
            leaves the lot (levels intact) holding the unfilled remainder;
            a full fill removes it.  The pending record outlives a partial
            so the remainder chase settles against the same lot.
            """
            key = _pending_key(getattr(f, "correlation_id", None))
            rec = pending_protective.get(key) if key is not None else None
            if rec is None:
                # A remainder-chase fill of a protective exit carries its
                # own correlation id; join it to the pending lot by
                # instrument + opposite side instead.
                for cand_key, cand in pending_protective.items():
                    lot_side = cand["lot"].side
                    fill_side = getattr(f, "side", None)
                    if (
                        cand["inst_id"] == f.instrument.instrument_id
                        and lot_side is not None
                        and fill_side is not None
                        and lot_side is not fill_side
                    ):
                        key, rec = cand_key, cand
                        break
            if rec is None:
                return
            lot = rec["lot"]
            inst_id = rec["inst_id"]
            filled = f.quantity.value
            if filled <= 0:
                return
            remaining_lot = lot.quantity.value - filled
            if remaining_lot > 0:
                lot.quantity = Quantity(value=remaining_lot)
            else:
                lots = active_brackets.get(inst_id, [])
                kept = [other for other in lots if other is not lot]
                if kept:
                    active_brackets[inst_id] = kept
                else:
                    active_brackets.pop(inst_id, None)
                pending_protective.pop(key, None)

        def _restore_protective(correlation_id: Any, order: Any) -> None:
            """Undo a pending exit that will never fill (rejection/zero-fill).

            The lot was never shrunk — shrinkage happens only in
            ``_settle_protective_fill`` — so restoring is dropping the
            pending record with the lot exactly as it stood: full size,
            original stop/target, re-armed for the next pierce.  The
            tag check keeps a plain order's rejection from touching the
            registry.
            """
            if getattr(order, "tag", None) != "backtest-protective-exit":
                return
            key = _pending_key(correlation_id)
            if key is not None:
                pending_protective.pop(key, None)

        def _on_fill(ev: OrderFilled) -> None:
            f = ev.fill
            recorded_fill_objects.append(f)
            # No money moves here. The engine has already debited this fill's
            # notional and fee from the one ledger inside the same operation
            # that booked the position, after proving the debit was affordable;
            # a subscriber debit is what let an overdraft raise AFTER the
            # booking and be swallowed by the bus (AC-2). This handler records
            # the fill and maintains the bracket bookkeeping.
            stop, target, trailing = order_legs.get(
                f.order_id.value, (None, None, None)
            )
            # A protective exit's legs are excluded from ``order_legs`` (they
            # describe the lot being exited, not a new bracket); the pending
            # registry carries them, so the record still shows the levels
            # this fill executed against (Finding 11).
            pending_legs = _protective_legs_for_fill(
                f.order_id.value, getattr(f, "correlation_id", None)
            )
            if pending_legs is not None:
                stop, target, trailing = pending_legs
            recorded_fills.append({
                "time": f.timestamp,
                # Which instrument this record is about, stated by the record
                # rather than recovered later. `BacktestResult.fills` is the
                # input the validation report's round trip counter reads, and
                # positions are per instrument: a counter that has to guess
                # which symbol a fill belonged to either merges two symbols into
                # one ledger (inventing round trips — a buy in one and a sell in
                # the other reads as a position closed) or refuses outright
                # (which is what it did whenever two symbols shared a timestamp,
                # i.e. most multi-symbol research runs). Stated here it is exact
                # and unconditional. AC-13.
                "instrument": str(f.instrument.instrument_id),
                "side": str(getattr(f.side, "value", f.side)).upper(),
                "price": float(f.price.value),
                "qty": float(f.quantity.value),
                "rejected": False,
                "reason": "",
                "exit_kind": _pending_exit_field(f, "kind", None),
                "dual_hit": _pending_exit_field(f, "dual_hit", False),
                # The levels the order carried, for a chart to draw.
                "stop": stop,
                "target": target,
                "trailing_jump": trailing,
            })
            inst_id = f.instrument.instrument_id
            # Confirmed protective quantity shrinks its lot now — and only
            # now (Finding 11).  The protective branch registers the
            # pending exit before submit; this fill is the first proof any
            # of it executed, so the lot loses exactly the filled amount
            # with its stop/target intact for whatever remains.  A
            # remainder-chase fill carries the same correlation family
            # through its order legs instead (see ``_flush_remainder``),
            # so settlement by correlation id covers it too.
            _settle_protective_fill(f)
            if (
                (stop is not None or trailing is not None)
                and pending_legs is None
            ):
                _register_bracket(f, stop, target, trailing)
            else:
                # A reducing fill with no legs shrinks the oldest opposite
                # lots FIFO; it must not pop the whole book and leave the
                # remainder unprotected. Protective-exit fills are tagged
                # and settled against their pending lot by confirmed
                # quantity above, so they never shrink a second lot here.
                fill_order = cache.get_order(f.order_id.value)
                is_protective_exit = (
                    fill_order is not None
                    and getattr(fill_order, "tag", None) == "backtest-protective-exit"
                ) or pending_legs is not None
                lots = active_brackets.get(inst_id)
                if lots and not is_protective_exit:
                    remaining = f.quantity.value
                    kept: list[_OpenBracket] = []
                    for lot in lots:
                        if remaining > 0 and lot.side is not f.side:
                            if lot.quantity.value <= remaining:
                                remaining -= lot.quantity.value
                                continue
                            lot.quantity = Quantity(
                                value=lot.quantity.value - remaining
                            )
                            remaining = Decimal("0")
                        kept.append(lot)
                    if kept:
                        active_brackets[inst_id] = kept
                    else:
                        active_brackets.pop(inst_id, None)
            pos = cache.get_position(f.instrument)
            if pos is None or pos.quantity.value == Decimal("0"):
                active_brackets.pop(inst_id, None)
                lot_opened_at.pop(inst_id, None)
            elif inst_id not in lot_opened_at:
                # When the CURRENT lot opened. A corporate action is owed only
                # by the lots that existed at its ex-date; a position opened
                # afterwards never held a pre-split share, and re-basing it
                # invented a gain (AC-19). Cleared above when the lot goes flat,
                # so a later lot gets its own stamp.
                lot_opened_at[inst_id] = f.timestamp

        bus.of_type(OrderFilled).subscribe(_on_fill)

        rejected_events = [0]

        def _on_rejected(ev: OrderRejected) -> None:
            rejected_events[0] += 1
            ts = getattr(ev.order, "reference_timestamp", None)
            stop, target, trailing = _legs_of(ev.order)
            # A rejected protective exit never executed: its lot stays at
            # full size with its levels intact and re-arms on the next
            # pierce (Finding 11).  Dropping the pending record without
            # restoring was the naked-position defect.
            _restore_protective(ev.correlation_id, ev.order)
            recorded_fills.append({
                "time": ts or self._clock.now(),
                # The same key the filled record carries, and for the same
                # reason: a rejection is a record about one instrument, and a
                # shape that names it only on the happy path is empty exactly
                # when something needs explaining. A rejected record is not
                # counted as a fill, so this is for the audit trail and for
                # anything grouping records by symbol.
                "instrument": str(ev.order.instrument.instrument_id),
                "side": str(getattr(ev.order.side, "value", ev.order.side)).upper(),
                "price": 0.0,
                "qty": float(ev.order.quantity.value),
                "rejected": True,
                "reason": ev.reason,
                "stop": stop,
                "target": target,
                "trailing_jump": trailing,
            })

        bus.of_type(OrderRejected).subscribe(_on_rejected)

        # A failure inside the order pipeline is republished as ErrorOccurred
        # and then isolated by the bus like any other subscriber. Right for a
        # live session — one bad order must not kill the process — wrong for a
        # backtest, whose whole output is a number about to be trusted. Keep the
        # first one and re-raise it out of `run()`.
        pipeline_errors: list[BaseException] = []

        def _on_pipeline_error(ev: ErrorOccurred) -> None:
            if not pipeline_errors:
                pipeline_errors.append(ev.error)

        bus.of_type(ErrorOccurred).subscribe(_on_pipeline_error)

        # Strategy engine (next_open) drives orders at next-open. The SAME
        # sizer the recording-only bridge below asks, built once for this
        # run — AC-5's parity half. Left to itself the engine falls back to
        # `unconfigured_sizer()` and the bridge to its own `abs(strength)`, so
        # the two ways a strategy emits would be sized by two different rules.
        #
        # `submit` is the engine's own `submit` (AC-22): the strategy hands its
        # sized, bracketed request straight to the pipeline instead of
        # publishing a command onto the bus for someone to pick up. The bus
        # stays a driver of market data into the run and a source of
        # observations out of it.
        sizer = self._resolve_sizer()
        # Fresh runtime per run: no cross-run leakage of bars or cached
        # indicator state. The engine ingests each candle into it and hands
        # the resulting view to the strategy via StrategyContext.analytics.
        from tradex_analytics.runtime import AnalyticsRuntime
        analytics = AnalyticsRuntime()
        strategy_engine = ReactiveStrategyEngine(
            bus,
            engine.submit,
            fill_reference="next_open",
            sizer=sizer,
            analytics=analytics,
            fill_delay_bars=self._latency_bars,
            # Read-only context views (Phase 6-7): the same cache and ledger
            # the risk manager reads, so a strategy's view of its position
            # and balance is the run's own book — no second source.
            positions_provider=lambda: cache.all_positions(),
            balance_provider=lambda: Money(amount=engine.cash_snapshot().cash),
        )
        strategy_engine.register(strategy)

        # Bind the OMS cache and the run clock BEFORE any order is submitted,
        # so the risk manager's rate window is anchored to backtest time, not
        # wall time (parity review area #8 / Task 4 clock fix).
        if self._risk_manager is not None:
            if not getattr(self._risk_manager, "positions_provider_bound", False):
                self._risk_manager.set_positions_provider(
                    lambda: list(cache.all_positions()),
                )
            if not getattr(self._risk_manager, "cash_provider_bound", False):
                self._risk_manager.bind_cash_provider(
                    lambda: engine.cash_snapshot().cash,
                )
            self._risk_manager.set_clock(self._clock)
            self._risk_manager.reset_rate_window()

        # Corp actions: applied to the shared PositionAccountant (and the ledger's
        # cash effects mirrored) at each bar's ex-date — before that bar's fill.
        applied_actions: dict[str, set[str]] = {}
        def _apply_ca_for(ts: datetime) -> None:
            if self._corporate_actions is None:
                return
            for pos in list(cache.all_positions()):
                self._apply_actions_due(
                    pos.instrument, position_manager, _apply_cash_delta,
                    ts, applied_actions, lot_opened_at, _rebase_bracket,
                )


        # Stamp the strategy version onto each signal's metadata (audit trail).
        # The strategy is fed events through the bus; signals are collected
        # from the strategy object after the stream (parity area #5).
        version = str(getattr(strategy, "version", "1.0.0"))

        # --- Recorded-signal bridge (same fill rule as the next_open engine) --
        # A strategy that RECORDS signals (appends to ``strategy.signals``)
        # instead of returning them from its callbacks never reaches the
        # strategy engine — the engine only bridges signals that ``on_bar`` /
        # ``on_quote`` RETURN. This bridge carries those, and it obeys the SAME
        # rule the engine does: a signal is deferred to the next Candle of its
        # instrument and filled at that candle's OPEN. It used to fill at the
        # signal bar's own close, which is a price the strategy could not have
        # known when it decided (AC-1).
        #
        # Which signals the engine has claimed (returned, and queued for
        # next_open) is tracked by identity, so a signal is bridged exactly once
        # whichever path carries it: a strategy that returns its signal keeps
        # its order flowing through the engine, a strategy that records it gets
        # the same fill at the same price, and a strategy that does both gets
        # one order, not two.
        claimed_signal_ids: set[int] = set()
        # Signals this bridge has taken — queued for the next bar or already
        # published. A signal recorded on bar N is queued *after* bar N is
        # processed, so the earliest bar it can fill against is N+1.
        bridged_signal_ids: set[int] = set()
        # Strong refs to bridged signals, kept for the run: without them a
        # flushed signal the strategy has since dropped from its list could
        # be freed and its id() recycled by a NEW signal, which the id dedup
        # would then falsely skip as already-bridged. Holding the objects
        # makes the id set exact object identity (bounded by the number of
        # bridged signals, like the fills list the run already retains).
        bridged_signal_refs: list[Signal] = []
        # Cursor into ``strategy.signals``: each recorded signal is examined
        # once at discovery, then held per instrument until that instrument's
        # next capture event queues it — the original rescan-per-event timing
        # (a cross-instrument signal queues at its own instrument's next
        # event, not eagerly at discovery). The protocol does NOT promise
        # append-only, so the cursor is validated each capture by length +
        # last-seen identity at signals[cursor-1]: shrink, clear+regrow,
        # replace-last, and most replacements reset discovery to re-read the
        # CURRENT list. Documented residual (sublinear-check tradeoff, as in
        # the provider probes): a middle-only replacement preserving length
        # AND the last element goes undetected; in-tree strategies append-only.
        # Already-bridged signals are
        # skipped by bridged_signal_ids on rediscovery, and signals removed
        # from the list are never queued from the cleared holdback — exactly
        # what the old full rescan did. A strong ref to the last-seen signal
        # is kept for the identity compare (no id() reuse hazard).
        recorded_cursor = 0
        last_seen_signal: Signal | None = None
        seen_by_instrument: dict[Any, list[Signal]] = {}
        # Deferred bridge signals, keyed by instrument, in arrival order.
        bridge_pending: dict[Any, list[tuple[int, Signal]]] = {}
        #: Per-instrument candle counts, so a bridge signal can be released
        #: ``latency_bars`` after the bar of ITS OWN instrument it was
        #: recorded on (P1.5). Task 20 item 14: mirror the strategy
        #: engine's per-instrument release bars (T6) — a single global
        #: index let other instruments' bars release this instrument's
        #: deferred signal early whenever latency_bars > 0.
        bar_count_by_instrument: dict[Any, int] = {}
        bridge_seq = 0

        def _capture_claimed() -> None:
            for pending in strategy_engine.pending_snapshot():
                claimed_signal_ids.add(id(pending["signal"]))

        def _capture_recorded(inst_id: Any) -> None:
            """Queue the signals this strategy recorded, for *inst_id*'s next
            candle. Called after each event, so a signal recorded while bar or
            quote N was processed can only fill from bar N+1 onwards.

            Skipped entirely once the engine has claimed a signal: a strategy
            that RETURNS its signals owns its own order flow, and its
            ``strategy.signals`` list is the full history including signals it
            has not returned yet. Bridging those would double-fill one on the
            engine's next-open queue. Callers must pick one way to emit — this
            bridge is for recording-only strategies.
            """
            nonlocal recorded_cursor, last_seen_signal
            if claimed_signal_ids:
                return
            signals = getattr(strategy, "signals", []) or []
            if len(signals) < recorded_cursor or (
                recorded_cursor > 0
                and signals[recorded_cursor - 1] is not last_seen_signal
            ):
                recorded_cursor = 0
                last_seen_signal = None
                seen_by_instrument.clear()
            for idx in range(recorded_cursor, len(signals)):
                signal = signals[idx]
                seen_by_instrument.setdefault(
                    signal.instrument.instrument_id, []
                ).append(signal)
            recorded_cursor = len(signals)
            last_seen_signal = signals[-1] if signals else None
            for signal in seen_by_instrument.pop(inst_id, []):
                if id(signal) in bridged_signal_ids or id(signal) in claimed_signal_ids:
                    continue
                bridged_signal_ids.add(id(signal))
                bridged_signal_refs.append(signal)
                bridge_pending.setdefault(inst_id, []).append((
                    bar_count_by_instrument.get(inst_id, 0), signal,
                ))

        def _maybe_protective_exit(candle: Candle) -> None:
            nonlocal protective_seq
            inst_id = candle.instrument.instrument_id
            lots = active_brackets.get(inst_id)
            if not lots:
                return
            pos = cache.get_position(candle.instrument)
            if pos is None or pos.quantity.value == Decimal("0"):
                active_brackets.pop(inst_id, None)
                return
            high = float(candle.ohlc.high.value)
            low = float(candle.ohlc.low.value)
            # Test each lot FIFO against the stop as it stood at the bar's
            # open (i.e. ratcheted by *prior* bars), THEN ratchet trailing
            # stops using this bar's extreme for subsequent bars. Ratcheting
            # first would stop a long out on the very bar that made the new
            # high, because the same bar's low is compared against a stop
            # derived from that same bar's high — an intrabar impossibility.
            # One exit per bar (the pre-existing throttle): the first lot
            # whose leg pierces exits; other lots stay protected.
            bracket: _OpenBracket | None = None
            kind: str | None = None
            level: float | None = None
            for lot in lots:
                # A stop-out on an already-submitted exit waits: its outcome
                # (fill/reject/zero-fill) is still being settled, and a second
                # submit against the same lot would double-exit the remainder.
                if any(rec["lot"] is lot for rec in pending_protective.values()):
                    continue
                lot_kind, lot_level = _protective_trigger(
                    candle, lot.side, lot.stop, lot.target,
                )
                if lot_level is not None and lot_kind is not None:
                    bracket, kind, level = lot, lot_kind, lot_level
                    break
            if bracket is None or level is None or kind is None:
                # Not triggered: advance every lot's trailing stop.
                for lot in lots:
                    if lot.trailing_jump is not None:
                        jump = lot.trailing_jump
                        if lot.side is OrderSide.BUY:
                            lot.high_water = max(lot.high_water, high)
                            lot.stop = max(lot.stop, lot.high_water - jump)
                        else:
                            lot.low_water = min(lot.low_water, low)
                            lot.stop = min(lot.stop, lot.low_water + jump)
                return
            # A triggered stop does not fill at its own level: it fills at the
            # worse of the modelled slippage past the trigger and the worst
            # price the bar actually printed (AC-19). A take-profit is a limit
            # order and is left alone — see `_stop_gap_price`.
            exit_price = _protective_fill_price(
                self._execution_policy, kind, bracket.side, level, candle,
                self._stop_gap_bps,
            )
            # Stop-first on a bar that pierces both legs is a convention, not an
            # observation: record that the bar was ambiguous.
            dual_hit = bracket.target is not None and stop_hit(
                candle, Price(value=Decimal(str(bracket.stop))), bracket.side
            ) and target_hit(
                candle, Price(value=Decimal(str(bracket.target))), bracket.side
            )
            # Size from the lot's remaining qty, capped by the live position:
            # the lot book alone can overstate the position (e.g. a bracketed
            # reducing fill registered its own lot), and submitting the raw
            # lot qty would oversell/flip the book.
            exit_qty = min(bracket.quantity.value, abs(pos.quantity.value))
            if exit_qty <= 0:
                return
            # Register the pending exit BEFORE submitting (Finding 11):
            # the fill settles synchronously inside submit, so the record
            # must exist first or there is nothing to settle against.
            # The lot keeps its full size and levels until a fill confirms
            # quantity, a rejection restores it whole, and a zero-fill ACK
            # leaves it armed for the next pierce.  Nothing shrinks here.
            protective_seq += 1
            correlation_id = CorrelationId(
                value=mint_correlation_id("backtest-protect", protective_seq),
            )
            pending_key = _pending_key(correlation_id) or ""
            pending_protective[pending_key] = {
                "lot": bracket,
                "inst_id": inst_id,
                "order_id": None,
                "stop": bracket.stop,
                "target": bracket.target,
                "trailing_jump": bracket.trailing_jump,
                "kind": kind,
                "dual_hit": dual_hit,
            }
            exit_side = (
                OrderSide.SELL if bracket.side is OrderSide.BUY else OrderSide.BUY
            )
            request = OrderRequest(
                instrument=bracket.instrument,
                side=exit_side,
                order_type=OrderType.MARKET,
                quantity=Quantity(value=exit_qty),
                price=Price(value=Decimal(str(exit_price))),
                correlation_id=correlation_id,
                tag="backtest-protective-exit",
                reference_timestamp=candle.timestamp,
                stop_loss_price=Price(value=Decimal(str(bracket.stop))),
                target_price=(
                    None if bracket.target is None
                    else Price(value=Decimal(str(bracket.target)))
                ),
                trailing_jump=(
                    None if bracket.trailing_jump is None
                    else Price(value=Decimal(str(bracket.trailing_jump)))
                ),
            )
            # Straight to the engine (AC-22) — the bus is not an order door.
            # Fills settle synchronously inside this call (the pending record
            # above is what they settle against); rejections restore via
            # ``_on_rejected``.  What remains is the zero-fill ACK and the
            # order-id join for remainder legs.
            receipt = engine.submit(request)
            rec = pending_protective.get(pending_key)
            if rec is not None:
                rec["order_id"] = str(receipt.order_id.value)
            confirmed = cache.get_order(receipt.order_id.value)
            if confirmed is not None and confirmed.filled_quantity.value <= 0:
                # Zero-fill ACK (no liquidity this bar): nothing executed,
                # so the lot stays whole and armed; the next pierce bar
                # re-submits.  Dropping the pending record here is the
                # restore — the lot was never shrunk.
                pending_protective.pop(pending_key, None)

        def _bridge_signal(signal: Signal, candle: Candle) -> None:
            """Publish *signal*'s order against *candle* — the bar AFTER the one
            it was decided on, priced at that bar's open."""
            nonlocal bridge_seq
            bridge_seq += 1
            open_price = Price(value=Decimal(str(candle.ohlc.open.value)))
            # The size is the sizer's, and the price it is sized against is the
            # one the order will actually carry — the next bar's open, not the
            # signal bar's close (AC-1). It used to be
            # `abs(signal.strength) if signal.strength else 1.0`, which sized
            # every shipped strategy (all of which emit strength=1.0) to one
            # share and disagreed with the engine path on every signal that
            # carried a number. A signal the sizer cannot size publishes
            # nothing, exactly as on the engine path.
            decision = sizer.size(signal, reference_price=open_price)
            if decision.quantity is None:
                log.error(
                    "backtest: dropped %s signal %r for %s — %s",
                    getattr(strategy, "strategy_id", "strategy"),
                    getattr(signal, "reason", ""), signal.instrument.instrument_id,
                    decision.reason,
                )
                return
            # Same declaration as the engine-driven paths: a recording-only
            # strategy's levels must reach the order too, or the two ways a
            # strategy can emit a signal would carry different protection.
            request = protective_request(
                signal=signal,
                entry=open_price,
                quantity=decision.quantity,
                correlation_id=CorrelationId(
                    value=mint_correlation_id("backtest-bridge", bridge_seq)
                ),
                tag=f"{getattr(strategy, 'strategy_id', 'strategy')}@{version}",
                reference_timestamp=candle.timestamp,
            )
            engine.submit(request)

        def _flush_bridge_pending(candle: Candle) -> None:
            """Fill the next bridge-deferred signal for *candle*'s instrument at
            its open, before the strategy sees the bar.

            Runs at the same point in the bar as the engine's own
            ``_flush_pending``, so a recorded signal and a returned one are
            filled at the same price from the same information. ONE signal per
            bar is the throttle this bridge has always applied ("signal N
            consumes candle N"), kept so a strategy holding several unmatched
            recorded signals still trades them as a ladder across bars instead
            of collapsing onto one bar's open.
            """
            queued = bridge_pending.get(candle.instrument.instrument_id)
            if not queued:
                return
            queued_at, signal = queued[0]
            # Not yet due: a recorded signal fills one bar of its own
            # instrument after it was recorded, plus any configured
            # latency (P1.5), counted in that instrument's bars (T6
            # semantics — see bar_count_by_instrument).
            inst_bar_count = bar_count_by_instrument.get(
                candle.instrument.instrument_id, 0
            )
            if inst_bar_count < queued_at + 1 + self._latency_bars:
                return
            queued.pop(0)
            _bridge_signal(signal, candle)

        def _track_resting(ev: OrderPlaced) -> None:
            if self._partial_fills and ev.order.order_type is OrderType.MARKET:
                resting_orders[ev.order.order_id.value] = {
                    "instrument_id": ev.order.instrument.instrument_id,
                    "since": self._clock.now(),
                }

        bus.of_type(OrderPlaced).subscribe(_track_resting)

        def _flush_remainder(candle: Candle) -> None:
            """Advance this instrument's resting orders on *candle*, as themselves.

            P0.2/T11. A volume-capped order keeps its identity, attributes and
            protection: the fill source simply gives it the next fill the bar's
            liquidity allows (none on a zero-volume bar) until it is complete.
            An order never trades on the bar that placed it or last advanced it,
            so one bar's volume cap is spent at most once.
            """
            inst_id = candle.instrument.instrument_id
            open_price = Price(value=Decimal(str(candle.ohlc.open.value)))
            for oid, rec in list(resting_orders.items()):
                if rec["instrument_id"] != inst_id or candle.timestamp <= rec["since"]:
                    continue
                order = engine.advance_resting(
                    OrderId(value=oid),
                    reference_timestamp=candle.timestamp,
                    price=open_price,
                )
                rec["since"] = candle.timestamp
                if (
                    order is None
                    or order.status in (
                        OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED,
                    )
                    or order.filled_quantity.value >= order.quantity.value
                ):
                    del resting_orders[oid]

        # Stream historical events through the unified pipeline.
        equity_curve_dec: list[Decimal] = [initial_capital]
        for event in data:
            if pipeline_errors:
                # A pipeline failure has already ended this run. Grinding the
                # rest of the window would only produce more numbers from a
                # book that is provably wrong; the run is discarded below.
                break
            if isinstance(event, Candle):
                # Apply due corporate actions BEFORE the bar's open fill.
                self._clock.set(event.timestamp)
                _event_inst_id = event.instrument.instrument_id
                bar_count_by_instrument[_event_inst_id] = (
                    bar_count_by_instrument.get(_event_inst_id, 0) + 1
                )
                _apply_ca_for(event.timestamp)
                _flush_bridge_pending(event)
                _flush_remainder(event)
                bus.publish(event)
                _capture_claimed()
                _capture_recorded(event.instrument.instrument_id)
                _maybe_protective_exit(event)
                # Point-in-time MTM at this bar's close.
                positions_now = {
                    p.instrument.instrument_id: p for p in cache.all_positions()
                }
                equity_curve_dec.append(
                    engine.cash_snapshot().cash
                    + self._mark_to_market(
                        positions_now, candles_by_id, event.timestamp,
                        timestamp_index=mtm_timestamp_index,
                    )
                )
            elif isinstance(event, Quote):
                self._clock.set(event.timestamp)
                bus.publish(event)
                _capture_claimed()
                _capture_recorded(event.instrument.instrument_id)
            elif isinstance(event, Fill):
                # A recorded fill is a bare `Fill`; the pipeline listens for the
                # `OrderFilled` EVENT. Publishing the raw object meant a
                # recorded tape booked zero fills and zero fees — the backtest
                # silently could not reproduce a real session.
                bus.publish(OrderFilled(fill=event))
                _capture_claimed()

        # --- Signals with no bar left to fill against -----------------------
        # Both paths defer to the next bar of their instrument, so anything
        # still queued when the data runs out has no price the strategy could
        # have known when it decided. It is reported, never filled against the
        # last candle (AC-1) — that flush is exactly the look-ahead it replaced.
        unfilled = len(strategy_engine.pending_snapshot()) + sum(
            len(queued) for queued in bridge_pending.values()
        )
        # T11: an order still resting when the data ends keeps what it filled;
        # only its unfilled remainder is released, and it is counted here.
        for oid in resting_orders:
            if not pipeline_errors:
                engine.cancel(OrderId(value=oid))
            unfilled += 1
        if unfilled and not pipeline_errors:
            log.warning(
                "backtest left %d signal(s) unfilled: the run ended before the "
                "bar they must fill against arrived. They are excluded from "
                "num_trades and the equity curve.",
                unfilled,
            )

        engine.shutdown()
        strategy_engine.dispose_all()

        if pipeline_errors:
            failure = pipeline_errors[0]
            log.error(
                "backtest pipeline failed and the run is discarded: %s: %s",
                type(failure).__name__, failure,
            )
            raise failure

        # --- Derive BacktestResult from pipeline state (unchanged fields) -----
        _all_signals = getattr(strategy, "signals", []) or []
        signals = _all_signals[_pre_signals:]
        for signal in signals:
            meta = getattr(signal, "metadata", None)
            if isinstance(meta, dict):
                meta.setdefault("strategy_version", version)

        filled_orders = [
            o for o in cache.all_orders()
            if o.status == OrderStatus.FILLED
        ]
        num_trades = len(filled_orders)
        # The engine's order gate (kill switch / arming) rejects before the
        # risk manager runs, so its count alone reports 0 for a fully blocked
        # run. The bus saw every rejection either way.
        rejected = max(
            self._risk_manager.rejected_count
            if self._risk_manager is not None else 0,
            rejected_events[0],
        )
        total_fees = engine.cash_snapshot().total_fees

        # The position book the run ended on. A corporate action is otherwise
        # invisible in a run's output: a split used to show up only as the
        # equity curve moving, which is indistinguishable from a gain (AC-19).
        end_positions = [
            {
                "instrument_id": str(p.instrument.instrument_id),
                "symbol": p.instrument.symbol,
                "quantity": float(p.quantity.value),
                "avg_price": float(p.avg_price.value),
                "realized_pnl": float(p.realized_pnl.amount),
            }
            for p in sorted(
                cache.all_positions(), key=lambda p: str(p.instrument.instrument_id)
            )
            if p.quantity.value != Decimal("0")
        ]

        # Build float equity curve and returns.
        equity_curve = [float(v) for v in equity_curve_dec]
        returns: list[float] = []
        for i in range(1, len(equity_curve)):
            prev = equity_curve[i - 1]
            returns.append((equity_curve[i] - prev) / prev if prev != 0.0 else 0.0)

        # C3: infer Sharpe frequency from candle timeframe when default "1m" is left on D1 data
        # ponytail: silent fallback when no timeframe — raise when strict mode needed
        frequency = self._sharpe_frequency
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
                    else:
                        log.warning("sharpe_frequency fallback to '1m': no timeframe on data[0]")
                else:
                    log.warning("sharpe_frequency fallback to '1m': no timeframe on data[0]")
            except Exception:
                pass

        # --- P1.4: richer metrics from the same canonical definitions --------
        # Per-trade stats come from round trips (one row per closed position),
        # never from ``num_trades`` (which counts fills). Equity-curve metrics
        # annualise with the same frequency the Sharpe already uses.
        periods = periods_per_year(frequency)
        if returns:
            mean_r = sum(returns) / len(returns)
            if len(returns) > 1:
                var_r = sum((r - mean_r) ** 2 for r in returns) / (len(returns) - 1)
                volatility = (var_r ** 0.5) * (periods ** 0.5)
            else:
                volatility = 0.0
            annualised_return = mean_r * periods
        else:
            volatility = 0.0
            annualised_return = 0.0
        run_max_dd = max_drawdown(equity_curve)
        calmar = (
            annualised_return / abs(run_max_dd) if run_max_dd != 0.0 else 0.0
        )
        stats = compute_statistics(
            round_trips_from_fills(recorded_fills),
            equity_curve=equity_curve,
            frequency=frequency,
        )

        # Risk x-ray: decompose the equity curve into drawdown episodes. The
        # episode decomposition requires strictly positive equity; an
        # (unexpected) non-positive point yields no episodes rather than a raise.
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
            total_return=total_return(equity_curve),
            sharpe=sharpe_ratio(returns, frequency=frequency),
            max_drawdown=run_max_dd,
            num_trades=num_trades,
            trades=signals,
            total_fees=float(total_fees),
            equity_curve=equity_curve,
            num_rejected=rejected,
            num_unfilled=unfilled,
            fills=sorted(recorded_fills, key=lambda f: f["time"]),
            # Same order as `fills`, same objects, no float round trip.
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
        )

    def _apply_actions_due(
        self,
        instrument: Any,
        position_manager: Any,
        apply_cash_delta: Callable[[Decimal], None],
        as_of: datetime | None,
        applied: dict[str, set[str]],
        lot_opened_at: dict[Any, datetime] | None = None,
        rebase_bracket: Callable[[Any, Decimal], None] | None = None,
    ) -> None:
        """Apply corporate actions with ex-date <= *as_of* to the shared
        PositionAccountant (and mirror their cash effects onto the ledger).

        Point-in-time: only actions already effective by *as_of* are applied,
        in ex-date order, and each action exactly once per run. The position
        math is delegated to ``PositionAccountant.on_corporate_action`` — the same
        ``apply_split`` / ``apply_dividend`` model the reactive pipeline uses
        (parity review area #4), so backtest, replay, paper, and live book
        corporate actions identically. *apply_cash_delta* is called with the
        same basis restatement (split) and per-share credit (dividend) the
        legacy private loop applied, so realized P&L and equity stay equal to
        the rupee. It writes to the engine's one ledger, which is also the
        affordability floor — an action that only moved a reporting copy would
        leave the gate reading a balance the run does not report.

        **Point-in-time has a second clause: the lot must have existed at the
        ex-date.** ``ex_date <= as_of`` says the action is *effective*; it does
        not say this position *held* the shares it re-bases. A run that entered
        after the ex-date and re-based anyway doubled a lot that never held a
        pre-split share, and then sold half of it at the pre-split price — a
        phantom gain, and the same class of look-ahead AC-19 exists to remove.
        *lot_opened_at* carries the bar each instrument's current lot opened on;
        an action whose ex-date predates it is skipped and burned (it can never
        be owed on that lot, and a lot opened later is owed nothing either).

        *rebase_bracket* re-scales an open protective pair by a split/bonus
        ratio. Without it, applying the split leaves the stop and target in the
        pre-split scale while the position is already re-based, so the next bar
        "pierces" a stop that is now far above the market and the run exits at
        roughly twice the traded price (AC-19).
        """
        if as_of is None or self._corporate_actions is None:
            return
        actions = [
            a
            for a in self._corporate_actions.get_typed(instrument.symbol)
            if a.ex_date and _parse_ex_date(a.ex_date) <= as_of.date()
        ]
        if not actions:
            return
        actions.sort(key=lambda a: a.ex_date)
        done = applied.setdefault(instrument.instrument_id, set())
        inst_id = instrument.instrument_id
        opened_on = (lot_opened_at or {}).get(inst_id)
        # Read the open position BEFORE applying (split re-bases qty; dividend
        # credit is per pre-action qty).
        existing = position_manager._cache.get_position(instrument)
        for action in actions:
            identity = _action_identity(action)
            if identity in done:
                continue
            done.add(identity)
            if existing is None:
                continue  # no open position — nothing to adjust
            if opened_on is not None and opened_on.date() > _parse_ex_date(action.ex_date):
                continue  # this lot was opened after the ex-date — not owed
            kind = action.action_type.upper()
            if kind in ("SPLIT", "BONUS") and action.ratio > 0:
                old_basis = existing.avg_price.value * existing.quantity.value
                position_manager.on_corporate_action(
                    instrument, kind, ratio=action.ratio,
                )
                existing = position_manager._cache.get_position(instrument)
                new_basis = existing.avg_price.value * existing.quantity.value
                apply_cash_delta(old_basis - new_basis)
                if rebase_bracket is not None:
                    rebase_bracket(inst_id, Decimal(str(action.ratio)))
            elif kind == "DIVIDEND":
                per_share = Decimal(str(action.amount))
                apply_cash_delta(q2(per_share * existing.quantity.value))
                position_manager.on_corporate_action(
                    instrument, "DIVIDEND", per_share=action.amount,
                )
                existing = position_manager._cache.get_position(instrument)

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


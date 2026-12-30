"""The one pipeline construction site (W3A T1/T5/T11).

``build_pipeline`` builds the bus, trading cache, risk manager and its
providers, the execution engine, the position accountant, the sizer, the
indicator runtime, the reactive strategy engine, the scan stage and
mark-to-market — in one place, for every mode. The composition root
(``tradex_runtime.startup``) and the backtest/replay drivers
(``tradex_replay.drivers``) supply adapters and plain values; neither may
construct ``ReactiveStrategyEngine(`` itself (W3A T5, guarded by test).

Mode branches do not live here: what differs between backtest, replay,
paper and live arrives as parameters (fill source, journal, guards,
error policy, execution knobs, cash source). R7: every live-only guard is
an explicit ``Guards`` field and none of them may be ``None``.
"""

from __future__ import annotations

import logging
import pickle
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from typing import Any, Final, Literal, Protocol

from tradex_domain.correlation_id import mint_correlation_id
from tradex_domain.enums import OrderStatus, Timeframe
from tradex_domain.events import (
    DomainEvent,
    ErrorOccurred,
    OrderCancelled,
    OrderFilled,
    OrderPlaced,
    OrderRejected,
    ScanCompleted,
    ScreenEvaluated,
)
from tradex_domain.execution import Fill
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle, Depth, Quote
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import RiskLimits, is_unbounded
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import CorrelationId, Money, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import (
    DEFAULT_STOP_GAP_BPS,
    FillSource,
    ProtectiveExitModel,
)
from tradex_execution.idempotency import FillDedup, MemoryIdempotencyGuard
from tradex_execution.mark_to_market import MarkToMarketService
from tradex_execution.position_accountant import PositionAccountant
from tradex_execution.risk import RiskBudget, RiskManager
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus
from tradex_strategy.core.engine import ReactiveStrategyEngine
from tradex_strategy.core.scanner import ScannerEngine
from tradex_strategy.core.sizing import DEFAULT_MAX_ORDER_VALUE, PositionSizer, account_sizer

log = logging.getLogger(__name__)
# NSE cash session, IST. Ticks outside it are ignored by the tick path.
_SESSION_OPEN, _SESSION_CLOSE = time(9, 15), time(15, 30)


class CashSource(Protocol):
    """Live source of available cash (and sizer equity). ``None`` = unknown."""

    def __call__(self) -> Decimal | None: ...


class CorporateActions(Protocol):
    """Corporate-action lookup by symbol (point-in-time application)."""

    def get_typed(self, symbol: str) -> Iterable[Any]: ...


@dataclass(frozen=True, slots=True)
class ExecutionKnobs:
    """The three strategy-engine knobs plus the protective-model knobs.

    Frozen by the wave-3 ruling: backtest pins ``fill_reference="next_open"``
    (and its latency); paper/live pass the configured values from the root.
    """

    fill_reference: str = "next_open"
    pending_max_age_bars: int = 0
    fill_delay_bars: int = 0
    stop_gap_bps: Decimal = DEFAULT_STOP_GAP_BPS
    execution_policy: str = "ohlc"
    partial_fills: bool = False
    strict_brackets: bool = True
    #: Check stops and targets, and fill ``next_open`` entries, on every quote
    #: instead of once per finished bar. A run without quotes then fills nothing.
    tick_exits: bool = False

    def __post_init__(self) -> None:
        if self.tick_exits and self.partial_fills:
            # The volume cap reads the whole bar's volume, which a tick inside
            # that bar cannot know yet.
            raise ValueError("tick_exits cannot be combined with partial_fills")

    @classmethod
    def backtest(cls, *, fill_delay_bars: int = 0, **kw: Any) -> ExecutionKnobs:
        return cls(fill_reference="next_open", fill_delay_bars=fill_delay_bars, **kw)


class AlwaysReady:
    """In-memory feed readiness for offline drivers: the tape is the data."""

    ready: Final = True


#: Compat alias for the pre-promotion private name.
_AlwaysReady = AlwaysReady


class MemoryBaselineStore:
    """In-memory risk-baseline store (the ``Guards`` backtest version)."""

    def __init__(self) -> None:
        self._rows: dict[str, Any] = {}

    def load_all(self) -> dict[str, Any]:
        return dict(self._rows)

    def save(self, baseline: Any) -> None:
        self._rows[str(baseline.strategy_id)] = baseline


@dataclass(frozen=True, slots=True)
class Guards:
    """Every live-only guard, as one explicit value (R7).

    No field may be ``None``: a guard that is absent is a guard that was
    silently dropped, which is the defect this type exists to make loud.
    Backtest/replay pass in-memory versions; live passes the durable ones.
    """

    idempotency_guard: Any
    fill_dedup: Any
    risk_baseline_store: Any
    feed_readiness: Any
    require_durable_events: bool
    fail_closed_cash: bool
    require_feed: bool = True
    require_risk: bool = True

    def __post_init__(self) -> None:
        for name in (
            "idempotency_guard",
            "fill_dedup",
            "risk_baseline_store",
            "feed_readiness",
            "require_durable_events",
            "fail_closed_cash",
            "require_feed",
            "require_risk",
        ):
            if getattr(self, name) is None:
                raise ValueError(f"Guards.{name} may not be None")
        for name in ("require_durable_events", "fail_closed_cash", "require_feed", "require_risk"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"Guards.{name} must be a bool")

    @classmethod
    def memory(cls, *, fail_closed_cash: bool = True) -> Guards:
        """In-memory guard set for backtest/replay drivers."""
        return cls(
            idempotency_guard=MemoryIdempotencyGuard(),
            fill_dedup=FillDedup(),
            risk_baseline_store=MemoryBaselineStore(),
            feed_readiness=AlwaysReady(),
            require_durable_events=False,
            fail_closed_cash=fail_closed_cash,
        )


@dataclass(frozen=True, slots=True)
class StrategyBinding:
    """One strategy bound to one instrument by the scan stage (T11)."""

    strategy_id: str
    instrument_id: str
    spec_hash: str


class ListEventSource:
    """An ``EventSource`` over a fixed sequence (drivers, tests, live root)."""

    def __init__(self, events: Sequence[Any] = ()) -> None:
        self._events = tuple(events)

    def events(self) -> Iterable[Any]:
        return iter(self._events)


class CallableClock:
    """Adapt a ``() -> datetime`` callable to the ``Clock`` port."""

    def __init__(self, fn: Callable[[], datetime]) -> None:
        self._fn = fn

    def now(self) -> datetime:
        return self._fn()

    def __call__(self) -> datetime:
        # PaperBroker's session gate calls clock() directly.
        return self._fn()

    def set(self, instant: datetime) -> None:  # wall-clock callables govern time
        del instant


def _opt_float(value: Decimal | None) -> float | None:
    # A fill record is float-valued like its price; the protective model is Decimal,
    # and a Decimal left in the record reaches the API as a JSON string.
    return None if value is None else float(value)


def _parse_ex_date(value: str) -> Any:
    from datetime import date

    return date.fromisoformat(value)


def _action_identity(action: Any) -> str:
    return f"{action.ex_date}|{action.action_type}|{action.amount}|{action.ratio}"


@dataclass(slots=True)
class _BridgeStrategyState:
    cursor: int = 0
    last_seen: Signal | None = None
    seen_by_instrument: dict[Any, list[Signal]] = field(default_factory=dict)


class Pipeline:
    """The constructed object graph plus the driver-facing step loop."""

    def __init__(self, **kw: Any) -> None:
        self.plan: PlanSpec = kw["plan"]
        self.source: Any = kw["source"]
        self.order_events: Any = kw["order_events"]
        self.clock: Any = kw["clock"]
        self.fill_source: Any = kw["fill_source"]
        self.journal: Any = kw["journal"]
        self.limits: RiskLimits = kw["limits"]
        self.guards: Guards = kw["guards"]
        self.on_handler_error: str = kw["on_handler_error"]
        self.cash_source: Any = kw["cash_source"]
        self.fees: FeeCalculator = kw["fees"]
        self.metrics: Any = kw["metrics"]
        self.corporate_actions: Any = kw["corporate_actions"]
        self.execution_knobs: ExecutionKnobs = kw["execution"]
        self.bus: Any = kw["bus"]
        self.cache: TradingCache = kw["cache"]
        self.risk_manager: RiskManager = kw["risk_manager"]
        self.engine: ExecutionEngine = kw["engine"]
        self.position_accountant: PositionAccountant = kw["position_accountant"]
        self.mark_to_market: MarkToMarketService = kw["mark_to_market"]
        self.strategy_engine: ReactiveStrategyEngine = kw["strategy_engine"]
        self.analytics: Any = kw.get("analytics")
        self.scanner_engine: ScannerEngine | None = kw["scanner_engine"]
        self.sizer: PositionSizer = kw["sizer"]
        self.protection: ProtectiveExitModel | None = kw["protection"]
        self.stages_run: list[str] = kw["stages_run"]
        self.bindings: list[StrategyBinding] = kw["bindings"]
        self.screened_instruments: list[str] = kw["screened_instruments"]
        self.scanned_instruments: list[str] = kw["scanned_instruments"]
        self.strategy_instances: list[Any] = kw["strategy_instances"]
        # Driver-visible run state (recorded by the bus handlers below).
        self.recorded_fills: list[dict[str, Any]] = []
        self.recorded_fill_objects: list[Fill] = []
        self.cost_by_order: dict[str, Decimal] = {}
        self.rejected_events: int = 0
        self.pipeline_errors: list[BaseException] = []
        self.equity_curve_dec: list[Decimal] = kw["equity_curve_dec"]
        self._record_backtest_state: bool = bool(kw.get("record_backtest_state", True))
        self._seen_candles: dict[Any, list[Candle]] = {}
        self._applied_actions: dict[str, set[str]] = {}
        self._claimed_signal_ids: set[int] = set()
        self._claimed_strategy_ids: set[str] = set()
        self._bridged_signal_ids: set[int] = set()
        self._bridged_signal_refs: list[Signal] = []
        self._bridge_pending: dict[Any, list[tuple[int, Signal]]] = {}
        self._bar_count_by_instrument: dict[Any, int] = {}
        self._bridge_seq: int = 0
        self._bridge_state: dict[int, _BridgeStrategyState] = {}
        self._collecting: list[DomainEvent] | None = None
        self._in_step: bool = False
        self._queued_candles: deque[Candle] = deque()
        self._last_tick_at: dict[Any, datetime] = {}
        self._wire_handlers()

    # -- stage chain -----------------------------------------------------

    @property
    def stage_log(self) -> list[str]:
        return list(self.stages_run)

    def register_strategy(self, strategy: Any) -> None:
        """Register one strategy instance (root/driver supplied)."""
        self.strategy_engine.register(strategy)
        self.strategy_instances.append(strategy)

    def end_warmup(self) -> None:
        """Close the warmup boundary before the first requested bar.

        Warmup bars were fed to analytics and to ``strategy.on_bar`` so their
        rolling state is primed, but they must leave no trace in the run:
        transient position/exit state is reset, and every signal emitted so
        far is marked as already seen by the recording bridge. The result
        derivation captures its own signal cursor after this call, so warmup
        signals are never reported as trades either.
        """
        for strategy in list(self.strategy_instances):
            reset = getattr(strategy, "reset_after_warmup", None)
            if callable(reset):
                reset()
            state = self._bridge_state.setdefault(id(strategy), _BridgeStrategyState())
            signals = getattr(strategy, "signals", []) or []
            state.cursor = len(signals)
            state.last_seen = signals[-1] if signals else None
            state.seen_by_instrument.clear()
        self._bridge_pending.clear()
        self._claimed_signal_ids.clear()
        self._claimed_strategy_ids.clear()
        self.strategy_engine.reset_warmup_state()
        self._bar_count_by_instrument.clear()

    # -- bus handlers (the one recording + protection wiring) ------------

    def _wire_handlers(self) -> None:
        if self.protection is not None:
            self.bus.of_type(OrderPlaced).subscribe(self.protection.on_placed)
            self.bus.of_type(OrderPlaced).subscribe(self.protection.track_resting)
        self.bus.of_type(OrderFilled).subscribe(self._on_fill)
        self.bus.of_type(OrderCancelled).subscribe(self._on_cancelled)
        self.bus.of_type(OrderRejected).subscribe(self._on_rejected)
        # Legacy fallback for callers delivering Candle directly on the bus
        # without going through Pipeline.push_candle() (the canonical push
        # sink wired by startup.py in Task 5).
        self.bus.of_type(Candle).subscribe(on_next=self._on_candle_push)
        if self.execution_knobs.tick_exits:
            self.bus.of_type(Quote).subscribe(on_next=self._on_tick_push)
        self.bus.of_type(ErrorOccurred).subscribe(self._on_pipeline_error)
        try:
            self.bus.of_type(DomainEvent).subscribe(on_next=self._tap)
        except Exception:  # pragma: no cover - bus doubles without of_type
            pass

    def _tap(self, ev: DomainEvent) -> None:
        if self._collecting is not None:
            self._collecting.append(ev)

    def _on_fill(self, ev: OrderFilled) -> None:
        f = ev.fill
        protection = self.protection
        if self._record_backtest_state:
            oid = str(f.order_id)
            fee = ev.fee_amount if ev.fee_amount is not None else Decimal("0")
            self.cost_by_order[oid] = self.cost_by_order.get(oid, Decimal("0")) + fee
            self.recorded_fill_objects.append(f)
            if protection is not None:
                stop, target, trailing = map(_opt_float, protection.fill_legs(f))
                exit_kind = protection.exit_field(f, "kind", None)
                dual_hit = protection.exit_field(f, "dual_hit", False)
            else:
                stop = target = trailing = None
                exit_kind, dual_hit = None, False
            self.recorded_fills.append({
                "time": f.timestamp,
                "instrument": str(f.instrument.instrument_id),
                "order_id": oid,
                "side": str(getattr(f.side, "value", f.side)).upper(),
                "price": float(f.price.value),
                "qty": float(f.quantity.value),
                "fee": float(fee),
                "rejected": False,
                # The reason of the signal behind the order that filled; a
                # protective exit has none of its own (``exit_kind`` names it).
                "reason": self.strategy_engine.signal_reason(getattr(f, "correlation_id", None)),
                "exit_kind": exit_kind,
                "dual_hit": dual_hit,
                "stop": stop,
                "target": target,
                "trailing_jump": trailing,
            })
        if protection is not None:
            protection.on_fill(f)
        cid = getattr(f, "correlation_id", None) or getattr(ev, "correlation_id", None)
        order = (
            self.cache.get_order(f.order_id.value)
            if getattr(f, "order_id", None) is not None
            else None
        )
        if order is None or order.status in (
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED,
        ):
            self.strategy_engine.prune_signal_reason(cid)

    def _on_cancelled(self, ev: OrderCancelled) -> None:
        if self.protection is not None:
            self.protection.on_cancelled(ev)
        cid = getattr(ev, "correlation_id", None) or getattr(ev.order, "correlation_id", None)
        self.strategy_engine.prune_signal_reason(cid)

    def _on_rejected(self, ev: OrderRejected) -> None:
        self.rejected_events += 1
        protection = self.protection
        if protection is not None:
            stop, target, trailing = map(_opt_float, protection.legs_of(ev.order))
            protection.restore(ev.correlation_id, ev.order)
        else:
            stop = target = trailing = None
        if self._record_backtest_state:
            ts = getattr(ev.order, "reference_timestamp", None)
            self.recorded_fills.append({
                "time": ts or self._now(),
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
        cid = getattr(ev, "correlation_id", None) or getattr(ev.order, "correlation_id", None)
        self.strategy_engine.prune_signal_reason(cid)

    def _on_candle_push(self, candle: Candle) -> None:
        """Guarded fallback for legacy callers feeding Candle directly to bus.

        Canonical push callers should use :meth:`push_candle` instead so
        clock/CA/flush/strategy/protection ordering matches :meth:`step`
        even when strategies are registered after :func:`build_pipeline`.
        """
        if self._in_step or self.protection is None:
            return
        self._set_clock(candle.timestamp)
        self._apply_ca_for(candle.timestamp)
        if self.execution_knobs.tick_exits:
            return
        self.protection.flush_remainder(candle)
        self.protection.maybe_exit(candle)

    def _on_tick_push(self, quote: Quote) -> None:
        """Queue the tick check behind the drain that delivered *quote*.

        Every mode reaches this through the bus: a backtest steps modelled
        quotes, paper and live publish the feed's.
        """
        stamp = quote.timestamp
        if self.strategy_engine.in_warmup or stamp is None:
            return
        if self.bus.defer_after_drain(lambda: self._run_tick(quote, stamp)) is not True:
            self._run_tick(quote, stamp)

    def _run_tick(self, quote: Quote, stamp: datetime) -> None:
        """Fill waiting entries, then check stops and targets, at one tick."""
        inst = quote.instrument.instrument_id
        at = to_ist_naive(stamp)
        if not _SESSION_OPEN <= at.time() <= _SESSION_CLOSE:
            return  # a pre-open or post-close print must not fill or stop anything
        previous = self._last_tick_at.get(inst)
        if previous is not None and at < previous:
            return  # a late print must not trigger a stop at a past price
        self._last_tick_at[inst] = at
        # The first print of a minute is that bar's open; only it can be a gap.
        at_open = previous is None or previous.replace(second=0, microsecond=0) != at.replace(
            second=0, microsecond=0
        )
        tick = Candle(
            instrument=quote.instrument,
            timeframe=Timeframe.M1,
            ohlc=OHLC(open=quote.ltp, high=quote.ltp, low=quote.ltp, close=quote.ltp),
            volume=Quantity(value=Decimal("0")),
            timestamp=stamp,
        )
        try:
            # The tick that closes a bar is also the first tick after it, so the
            # strategy must see that bar before this tick fills anything.
            self._drain_candles()
            self._set_clock(stamp)
            self._apply_ca_for(stamp)
            if self._use_bridge:
                self._flush_bridge_pending(tick)
            self.strategy_engine.flush_pending(tick, trigger=quote)
            if self.protection is not None:
                self.protection.flush_remainder(tick)
                self.protection.maybe_exit(tick, at_open=at_open)
        except Exception as exc:  # noqa: BLE001 - the bus only logs a deferred failure
            self.bus.publish(ErrorOccurred(error=exc))

    def _drain_candles(self) -> None:
        while self._queued_candles:
            self.step(self._queued_candles.popleft())

    @property
    def _use_bridge(self) -> bool:
        return (
            self._record_backtest_state
            and self.execution_knobs.fill_reference != "signal_close"
        )

    def _on_pipeline_error(self, ev: ErrorOccurred) -> None:
        if not self.pipeline_errors:
            self.pipeline_errors.append(ev.error)
        if self.on_handler_error == "count_and_continue":
            log.error("pipeline error: %s", ev.error)
            if self.metrics is not None:
                counter = getattr(self.metrics, "counter", None)
                if callable(counter):
                    try:
                        counter("engine.errors.total").inc()
                    except Exception:  # pragma: no cover - metrics double
                        pass

    # -- clock / corporate actions / MTM ---------------------------------

    def _now(self) -> datetime:
        return self.clock.now()

    def _set_clock(self, ts: datetime) -> None:
        setter = getattr(self.clock, "set", None)
        if callable(setter):
            setter(ts)
            return
        advance = getattr(self.clock, "advance", None)
        if callable(advance):
            try:
                advance(ts)
            except TypeError:
                advance(ts)  # type: ignore[arg-type]

    def _apply_cash_delta(self, delta: Decimal) -> None:
        snapshot = self.engine.cash_snapshot()
        self.engine.restore_cash(snapshot.cash + Decimal(str(delta)), snapshot.total_fees)

    def _apply_ca_for(self, ts: datetime) -> None:
        if self.corporate_actions is None:
            return
        for pos in list(self.cache.all_positions()):
            self._apply_actions_due(pos.instrument, ts)

    def _apply_actions_due(self, instrument: Any, as_of: datetime | None) -> None:
        """Apply due corporate actions to *instrument*'s open lot (point-in-time).

        Moved verbatim in behaviour from the deleted second wiring in
        ``backtest.py``: ex-date order, once each, only lots opened
        before the ex-date, split re-bases the open bracket with the position.
        """
        if as_of is None or self.corporate_actions is None:
            return
        actions = [
            a for a in self.corporate_actions.get_typed(instrument.symbol)
            if a.ex_date and _parse_ex_date(a.ex_date) <= as_of.date()
        ]
        if not actions:
            return
        actions.sort(key=lambda a: a.ex_date)
        done = self._applied_actions.setdefault(instrument.instrument_id, set())
        inst_id = instrument.instrument_id
        protection = self.protection
        lot_opened_at = protection.lot_opened_at if protection is not None else {}
        opened_on = lot_opened_at.get(inst_id)
        existing = self.position_accountant._cache.get_position(instrument)
        for action in actions:
            identity = _action_identity(action)
            if identity in done:
                continue
            done.add(identity)
            if existing is None:
                continue
            # A lot bought on the ex-date already paid the post-action price.
            if opened_on is not None and opened_on.date() >= _parse_ex_date(action.ex_date):
                continue
            kind = action.action_type.upper()
            if kind in ("SPLIT", "BONUS") and action.ratio > 0:
                old_basis = existing.avg_price.value * existing.quantity.value
                self.position_accountant.on_corporate_action(
                    instrument, kind, ratio=action.ratio,
                )
                existing = self.position_accountant._cache.get_position(instrument)
                new_basis = existing.avg_price.value * existing.quantity.value
                self._apply_cash_delta(old_basis - new_basis)
                if protection is not None:
                    protection.rebase_bracket(inst_id, Decimal(str(action.ratio)))
            elif kind == "DIVIDEND":
                per_share = Decimal(str(action.amount))
                self._apply_cash_delta(per_share * existing.quantity.value)
                self.position_accountant.on_corporate_action(
                    instrument, "DIVIDEND", per_share=action.amount,
                )
                existing = self.position_accountant._cache.get_position(instrument)

    def _record_mtm(self, as_of: datetime) -> None:
        if not self._record_backtest_state:
            return
        mtm = Decimal("0")
        for pos in self.cache.all_positions():
            qty = pos.quantity.value
            if qty == Decimal("0"):
                continue
            bars = self._seen_candles.get(pos.instrument.instrument_id, [])
            if not bars:
                continue
            last_close = bars[-1].ohlc.close.value
            if not isinstance(last_close, Decimal):
                last_close = Decimal(str(last_close))
            from tradex_domain.market import Quote as _Quote

            quote = _Quote(
                instrument=pos.instrument,
                ltp=Price(value=last_close),
                timestamp=as_of,
            )
            selected = MarkToMarketService.select_mark(pos, quote)
            mark = selected[0].value if selected is not None else last_close
            mtm += qty * mark
        self.equity_curve_dec.append(self.engine.cash_snapshot().cash + mtm)

    # -- recorded-signal bridge (step drivers only) -----------------------

    def _capture_claimed(self) -> None:
        for pending in self.strategy_engine.pending_snapshot():
            self._claimed_signal_ids.add(id(pending["signal"]))
            sid = pending.get("strategy_id")
            if sid:
                self._claimed_strategy_ids.add(str(sid))

    def _capture_recorded(self, inst_id: Any) -> None:
        for strategy in list(self.strategy_instances):
            sid = str(getattr(strategy, "strategy_id", ""))
            if sid and sid in self._claimed_strategy_ids:
                continue
            state = self._bridge_state.setdefault(id(strategy), _BridgeStrategyState())
            signals = getattr(strategy, "signals", []) or []
            if len(signals) < state.cursor or (
                state.cursor > 0 and signals[state.cursor - 1] is not state.last_seen
            ):
                state.cursor = 0
                state.last_seen = None
                state.seen_by_instrument.clear()
            for idx in range(state.cursor, len(signals)):
                signal = signals[idx]
                state.seen_by_instrument.setdefault(
                    signal.instrument.instrument_id, []
                ).append(signal)
            state.cursor = len(signals)
            state.last_seen = signals[-1] if signals else None
            for signal in state.seen_by_instrument.pop(inst_id, []):
                if id(signal) in self._bridged_signal_ids or id(signal) in self._claimed_signal_ids:
                    continue
                self._bridged_signal_ids.add(id(signal))
                self._bridged_signal_refs.append(signal)
                self._bridge_pending.setdefault(inst_id, []).append((
                    self._bar_count_by_instrument.get(inst_id, 0), signal,
                ))

    def _bridge_signal(self, signal: Signal, candle: Candle) -> None:
        self._bridge_seq += 1
        open_price = Price(value=Decimal(str(candle.ohlc.open.value)))
        owner = next(
            (s for s in self.strategy_instances if signal in (getattr(s, "signals", []) or [])),
            None,
        )
        sid = getattr(owner, "strategy_id", "strategy") if owner is not None else "strategy"
        version = str(getattr(owner, "version", "1.0.0")) if owner is not None else "1.0.0"
        correlation_id = CorrelationId(
            value=mint_correlation_id("backtest-bridge", self._bridge_seq)
        )
        self.strategy_engine.note_signal_reason(correlation_id, getattr(signal, "reason", "") or "")
        request = self.strategy_engine.pipeline_for(sid).build_request(
            signal, open_price, sid,
            correlation_id=correlation_id,
            tag=f"{sid}@{version}",
            reference_timestamp=candle.timestamp,
        )
        if request is None:
            self.strategy_engine.prune_signal_reason(correlation_id)
            return
        self.engine.submit(request)

    def _flush_bridge_pending(self, candle: Candle) -> None:
        queued = self._bridge_pending.get(candle.instrument.instrument_id)
        if not queued:
            return
        queued_at, signal = queued[0]
        inst_bar_count = self._bar_count_by_instrument.get(
            candle.instrument.instrument_id, 0
        )
        # A tick after the signal's bar is already "the next bar" of bar mode.
        next_bar = 0 if self.execution_knobs.tick_exits else 1
        if inst_bar_count < queued_at + next_bar + self.execution_knobs.fill_delay_bars:
            return
        queued.pop(0)
        self._bridge_signal(signal, candle)

    # -- step / run / snapshot / close ------------------------------------

    def pending_count(self) -> int:
        return len(self.strategy_engine.pending_snapshot()) + sum(
            len(q) for q in self._bridge_pending.values()
        )

    def push_candle(self, candle: Candle) -> list[DomainEvent]:
        """Canonical push sink for completed candles (wired by ``startup.py``).

        Delegates directly to :meth:`step` under the bus's re-entrant lock when
        present (``ThreadSafeReactiveBus.serialized()``) so quote-driven closes,
        session-close flushes, and recovery deliveries never interleave inside
        :meth:`step` or deadlock with ``bus.publish()``.
        When invoked re-entrantly during an active bus drain (e.g., from
        ``SessionBarAggregator`` inside ``bus.publish(quote)``), defers
        :meth:`step` until immediately after the active drain clears so
        ``bus.publish(candle)`` inside :meth:`step` runs synchronously
        (preserving single ``analytics.ingest``, ``strategy.on_bar`` before
        ``protection.maybe_exit``, and single ``protection.maybe_exit``).
        """
        serialized = getattr(self.bus, "serialized", None)
        with serialized() if callable(serialized) else nullcontext():
            defer = getattr(self.bus, "defer_after_drain", None)
            if callable(defer):
                def _run_deferred() -> None:
                    self.step(candle)

                if self.execution_knobs.tick_exits:
                    if defer(self._drain_candles) is True:
                        self._queued_candles.append(candle)
                        return []
                elif defer(_run_deferred) is True:
                    return []
            return self.step(candle)

    def step(self, event: Any, *, warmup: bool = False) -> list[DomainEvent]:
        """Advance the pipeline by one event; returns domain events emitted.

        ``warmup=True`` feeds the event to the strategy engine (analytics and
        ``strategy.on_bar``) but records nothing: no orders are published, no
        bridge signals are queued, and no equity mark is taken. Call
        :meth:`end_warmup` once, before the first requested-window event.
        """
        collected: list[DomainEvent] = []
        previous = self._collecting
        self._collecting = collected
        self._in_step = True
        use_bridge = self._use_bridge
        on_bars = not self.execution_knobs.tick_exits
        try:
            if isinstance(event, Candle):
                self._set_clock(event.timestamp)
                if self.analytics is not None:
                    self.analytics.ingest(event)
                if self._record_backtest_state:
                    self._seen_candles.setdefault(
                        event.instrument.instrument_id, []
                    ).append(event)
                inst = event.instrument.instrument_id
                self._bar_count_by_instrument[inst] = (
                    self._bar_count_by_instrument.get(inst, 0) + 1
                )
                self._apply_ca_for(event.timestamp)
                if warmup:
                    self.strategy_engine.begin_warmup()
                    try:
                        self.bus.publish(event)
                    finally:
                        self.strategy_engine.end_warmup()
                    return collected
                if use_bridge and on_bars:
                    self._flush_bridge_pending(event)
                if self.protection is not None and on_bars:
                    self.protection.flush_remainder(event)
                self.bus.publish(event)
                if use_bridge:
                    self._capture_claimed()
                    self._capture_recorded(inst)
                if self.protection is not None and on_bars:
                    self.protection.maybe_exit(event)
                self._record_mtm(event.timestamp)
            elif isinstance(event, Quote):
                self._set_clock(event.timestamp)
                if warmup:
                    self.strategy_engine.begin_warmup()
                    try:
                        self.bus.publish(event)
                    finally:
                        self.strategy_engine.end_warmup()
                    return collected
                self.bus.publish(event)
                if use_bridge:
                    self._capture_claimed()
                    self._capture_recorded(event.instrument.instrument_id)
            elif isinstance(event, Depth):
                if event.timestamp is not None:
                    self._set_clock(event.timestamp)
                if warmup:
                    self.strategy_engine.begin_warmup()
                    try:
                        self.bus.publish(event)
                    finally:
                        self.strategy_engine.end_warmup()
                    return collected
                self.bus.publish(event)
                if use_bridge:
                    self._capture_claimed()
                    self._capture_recorded(event.instrument.instrument_id)
            elif isinstance(event, Fill):
                if warmup:
                    return collected
                self.bus.publish(OrderFilled(fill=event))
                if use_bridge:
                    self._capture_claimed()
            elif isinstance(event, DomainEvent):
                self.bus.publish(event)
            else:
                self.bus.publish(event)
        finally:
            self._collecting = previous
            self._in_step = False
        return collected

    def _iter_source(self) -> Iterable[Any]:
        events_fn = getattr(self.source, "events", None)
        if callable(events_fn):
            return events_fn()
        if isinstance(self.source, Iterable):
            return self.source
        return ()

    def run(self) -> None:
        """Step every event from ``source``. ``"abort"`` re-raises the first
        pipeline error after the loop (the driver owns teardown ordering)."""
        for event in self._iter_source():
            if self.on_handler_error == "abort" and self.pipeline_errors:
                break
            self.step(event)
        if self.on_handler_error == "abort" and self.pipeline_errors:
            raise self.pipeline_errors[0]

    def snapshot(self) -> bytes:
        """Best-effort state snapshot: cache projection + cash ledger."""
        snap = self.engine.cash_snapshot()
        payload = {
            "cache": self.cache.snapshot(),
            "cash": snap.cash,
            "total_fees": snap.total_fees,
            "recorded_fills": len(self.recorded_fills),
            "equity_curve_dec": list(self.equity_curve_dec),
        }
        return pickle.dumps(payload)

    def restore(self, state: bytes) -> None:
        payload = pickle.loads(state)  # noqa: S301 - own snapshot bytes
        self.cache.restore(payload["cache"])
        self.engine.restore_cash(payload["cash"], payload["total_fees"])
        self.equity_curve_dec = list(payload["equity_curve_dec"])

    def close(self) -> None:
        self.engine.shutdown()
        self.strategy_engine.dispose_all()


def build_pipeline(
    *,
    plan: PlanSpec,
    source: Any,
    order_events: Any,
    clock: Any,
    fill_source: FillSource,
    journal: Any,
    limits: RiskLimits,
    guards: Guards,
    on_handler_error: Literal["abort", "count_and_continue"],
    opening_cash: Money | None,
    cash_source: CashSource | None,
    fees: FeeCalculator,
    metrics: Any,
    bus_threading: Literal["plain", "serialized"],
    corporate_actions: CorporateActions | None,
    execution: ExecutionKnobs,
    # Driver/root extras (defaults preserve the §3.2 signature call shape):
    bus: Any = None,
    strategies: Sequence[Any] = (),
    sizer: PositionSizer | None = None,
    risk_manager: RiskManager | None = None,
    live_orders_enabled: bool = True,
    allow_short: bool = False,
    budgets: dict[str, RiskBudget] | None = None,
    reject_unknown_market_value: bool = False,
    scanner_market: Any = None,
    scanner_call_interval: float = 0.0,
    scanner_as_of: Callable[[], datetime] | None = None,
    analytics: Any = None,
    anchor_opening_cash: bool = True,
    record_backtest_state: bool = True,
) -> Pipeline:
    """Construct the one pipeline (W3A T1). See module docstring."""
    if fees is None:
        raise ValueError("build_pipeline: fees are mandatory (wave-3 ruling)")
    if journal is None:
        raise ValueError("build_pipeline: journal is mandatory (every mode)")
    if limits is None:
        raise ValueError("build_pipeline: limits are mandatory (C6)")
    if clock is None:
        raise ValueError("build_pipeline: clock is mandatory")
    if fill_source is None:
        raise ValueError("build_pipeline: fill_source is mandatory")
    if on_handler_error not in ("abort", "count_and_continue"):
        raise ValueError(f"build_pipeline: unknown on_handler_error {on_handler_error!r}")
    if bus_threading not in ("plain", "serialized"):
        raise ValueError(f"build_pipeline: unknown bus_threading {bus_threading!r}")
    _ = guards  # validated by Guards.__post_init__

    # 1. Bus (inside, from bus_threading + metrics; root may inject its own).
    if bus is None:
        bus = ReactiveBus(metrics=metrics)
        if bus_threading == "serialized":
            bus = ThreadSafeReactiveBus(bus)

    cache = TradingCache()
    position_accountant = PositionAccountant(cache)

    # 2. Risk manager (inside, from mandatory limits) or the caller's own.
    supplied_risk = risk_manager is not None
    if risk_manager is None:
        risk_manager = RiskManager(
            limits=limits,
            live_orders_enabled=live_orders_enabled,
            allow_short=allow_short,
            budgets=budgets,
            reject_unknown_market_value=reject_unknown_market_value,
            metrics=metrics,
            baseline_store=guards.risk_baseline_store,
            clock=clock,
        )

    # Fill source cache binding (paper book/slippage seam).
    bind_cache = getattr(fill_source, "bind_cache", None)
    if callable(bind_cache):
        bind_cache(cache)

    # 3. Execution engine (inside).
    opening_amount: Decimal | None = None
    if anchor_opening_cash and opening_cash is not None:
        opening_amount = (
            opening_cash.amount if isinstance(opening_cash, Money)
            else Decimal(str(opening_cash))
        )
    engine = ExecutionEngine(
        bus,
        fill_source,
        risk_manager=risk_manager,
        idempotency_guard=guards.idempotency_guard,
        cache=cache,
        metrics=metrics,
        fee_calculator=fees,
        cash=opening_amount,
        allow_negative_cash=False,
        feed_supervisor=guards.feed_readiness,
        event_store=journal,
        fill_dedup=guards.fill_dedup,
        require_risk=guards.require_risk,
        require_feed=guards.require_feed,
        require_durable_events=guards.require_durable_events,
    )

    # Risk providers (inside). A caller-supplied manager keeps the backtest
    # binding discipline: positions + ledger cash, bound once.
    if not getattr(risk_manager, "positions_provider_bound", False):
        risk_manager.set_positions_provider(lambda: list(cache.all_positions()))
    if not supplied_risk:
        risk_manager.set_orders_provider(cache.all_orders)
        risk_manager.set_price_provider(cache.get_quote)
    risk_manager.set_clock(clock)
    risk_manager.reset_rate_window()
    if guards.fail_closed_cash and not supplied_risk and cash_source is not None:
        risk_manager.bind_cash_provider(cash_source)
        risk_manager.fail_closed_cash = True
    elif not getattr(risk_manager, "cash_provider_bound", False) and (
        not engine.cash_anchor_missing or supplied_risk
    ):
        # Bind the ledger provider when a ledger exists, or when the caller
        # supplied the risk manager (backtest binding discipline: a supplied
        # manager expects the ledger provider even when the engine was
        # constructed without a cash argument — its snapshot reads 0 and
        # the gate refuses BUYs rather than skipping the check). An
        # unanchored, non-supplied engine (backtest-mode boot, cash seeded
        # later by the root) must not read as a zero balance:
        # ``cash_snapshot()`` returns a disabled ZERO snapshot when no
        # ledger exists — never None — so the existence test must be the
        # anchor flag, not the snapshot value.
        risk_manager.bind_cash_provider(lambda: engine.cash_snapshot().cash)

    # 4. Mark-to-market (the survivor: MarkToMarketService).
    mark_to_market = MarkToMarketService(cache, bus, metrics=metrics)

    # 5. Protective model: ONE construction, capability-gated on the fill
    #    source. Any source that does not manage bracket legs at a venue
    #    (SimulatedFillSource, PaperFillSource, PaperBookFillSource, etc.)
    #    gets the identical stop/target/resting-order model.
    protection: ProtectiveExitModel | None = None
    if not getattr(fill_source, "manages_brackets_on_venue", False):
        protection = ProtectiveExitModel(
            engine=engine,
            cache=cache,
            clock=clock,
            execution_policy=execution.execution_policy,
            stop_gap_bps=execution.stop_gap_bps,
            partial_fills=execution.partial_fills,
        )

    # 6. Sizer (inside, one equity source = cash_source/opening cash).
    if sizer is None:
        mov = plan.sizing.get("max_order_value") if plan.sizing else None
        if mov is None:
            mov = (
                DEFAULT_MAX_ORDER_VALUE
                if limits is None or limits.max_order_value is None
                or is_unbounded(limits.max_order_value)
                else limits.max_order_value
            )
        risk_fraction_raw = plan.sizing.get("risk_fraction") if plan.sizing else None
        sizer = account_sizer(
            equity=Decimal("0"),
            max_order_value=mov,
            risk_fraction=(
                Decimal(str(risk_fraction_raw)) if risk_fraction_raw is not None else None
            ),
            equity_source=cash_source if guards.fail_closed_cash else None,
            label="account",
        )

    # 7. Indicator runtime (inside; kept import path per brief row 24).
    if analytics is None:
        from tradex_analytics.runtime import AnalyticsRuntime

        analytics = AnalyticsRuntime()

    # 8. Strategy engine — the ONE construction site (T5).
    strategy_engine = ReactiveStrategyEngine(
        bus,
        engine.submit,
        fill_reference=execution.fill_reference,
        pending_max_age_bars=execution.pending_max_age_bars,
        fill_delay_bars=execution.fill_delay_bars,
        fill_on_tick=execution.tick_exits,
        sizer=sizer,
        analytics=analytics,
        analytics_managed_externally=True,
        signal_reasons_managed_externally=True,
        positions_provider=lambda: cache.all_positions(),
        balance_provider=lambda: Money(amount=engine.cash_snapshot().cash),
        orders_provider=lambda: cache.all_orders(),
        strict_brackets=execution.strict_brackets,
    )

    scanner_engine: ScannerEngine | None = None
    if scanner_market is not None:
        scanner_engine = ScannerEngine(
            market=scanner_market,
            min_call_interval=scanner_call_interval,
            as_of=scanner_as_of,
        )
        bus.of_type(Candle).subscribe(on_next=scanner_engine.consume)

    # 9. Stage chain: universe -> screen -> scan -> strategy -> risk (T11).
    stages_run: list[str] = []
    universe_ids: list[str] = list(plan.universe)
    stages_run.append("universe")

    # Stage evidence is journalled (T11 second half): pass-through stages
    # (no spec) emit too, with spec_present=False, so the journal proves
    # the chain executed. run_id derives from the plan hash — deterministic
    # for a given plan, so golden digests stay reproducible (R11).
    plan_hash = plan.spec_hash()
    run_id = f"plan:{plan_hash[:16]}"

    def _emit_stage(event: DomainEvent) -> None:
        journal.append(event)
        bus.publish(event)

    screened = list(universe_ids)
    if plan.screen is not None and scanner_engine is not None:
        instruments = [
            Equity.of(*iid.split(":", 1)) if ":" in iid else Equity.of("NSE", iid)
            for iid in universe_ids
        ]
        results = scanner_engine.screen(plan.screen, instruments)
        screened = [str(r.instrument.instrument_id) for r in results]
    stages_run.append("screen")
    _emit_stage(ScreenEvaluated(
        run_id=run_id,
        spec_hash=plan_hash,
        universe_count=len(universe_ids),
        screened_count=len(screened),
        spec_present=plan.screen is not None,
        timestamp=clock.now(),
    ))

    scanned = list(screened)
    if plan.scan is not None and scanner_engine is not None:
        scan_results = scanner_engine.run(plan.scan)
        scanned = [str(r.instrument.instrument_id) for r in scan_results]
    stages_run.append("scan")

    bindings = [
        StrategyBinding(
            strategy_id=plan.strategy.id,
            instrument_id=iid,
            spec_hash=plan_hash,
        )
        for iid in scanned
    ]
    _emit_stage(ScanCompleted(
        run_id=run_id,
        spec_hash=plan_hash,
        candidate_count=len(scanned),
        bindings_count=len(bindings),
        spec_present=plan.scan is not None,
        timestamp=clock.now(),
    ))

    stages_run.append("strategy")
    # Pre-strategy Candle ingestion for legacy direct bus.publish(candle)
    # callers when strategies=[...] are passed to build_pipeline(). Skipped
    # during Pipeline.step() (which already ingests before publishing).
    pipeline_ref: list[Pipeline] = []

    def _ingest_candle_if_direct_bus(candle: Candle) -> None:
        if pipeline_ref and pipeline_ref[0]._in_step:
            return
        target = pipeline_ref[0].analytics if pipeline_ref else analytics
        if target is not None:
            target.ingest(candle)

    bus.of_type(Candle).subscribe(on_next=_ingest_candle_if_direct_bus)

    registered: list[Any] = []
    for strategy in strategies:
        spec = getattr(strategy, "spec", None)
        if spec is not None:
            from tradex_strategy.core.spec_validator import validate_strategy_spec

            problems = validate_strategy_spec(spec)
            if problems:
                raise ValueError(
                    f"strategy {spec.id!r} declared requirements the platform "
                    f"cannot meet: {'; '.join(problems)}"
                )
        strategy_engine.register(strategy)
        registered.append(strategy)

    stages_run.append("risk")

    opening_dec = opening_amount if opening_amount is not None else Decimal("0")
    pipeline = Pipeline(
        plan=plan,
        source=source,
        order_events=order_events,
        clock=clock,
        fill_source=fill_source,
        journal=journal,
        limits=limits,
        guards=guards,
        on_handler_error=on_handler_error,
        cash_source=cash_source,
        fees=fees,
        metrics=metrics,
        corporate_actions=corporate_actions,
        execution=execution,
        bus=bus,
        cache=cache,
        risk_manager=risk_manager,
        engine=engine,
        position_accountant=position_accountant,
        mark_to_market=mark_to_market,
        strategy_engine=strategy_engine,
        analytics=analytics,
        scanner_engine=scanner_engine,
        sizer=sizer,
        protection=protection,
        stages_run=stages_run,
        bindings=bindings,
        screened_instruments=screened,
        scanned_instruments=scanned,
        strategy_instances=registered,
        equity_curve_dec=[opening_dec],
        record_backtest_state=record_backtest_state,
    )
    pipeline_ref.append(pipeline)
    return pipeline


__all__ = [
    "CallableClock",
    "CashSource",
    "CorporateActions",
    "ExecutionKnobs",
    "Guards",
    "ListEventSource",
    "MemoryBaselineStore",
    "Pipeline",
    "StrategyBinding",
    "build_pipeline",
]

"""Characterization: remaining clock/parity risks (Task 5).

Each test pins one row that used to sit in docs/DIVERGENCE.md. Nothing here is
xfail: a row is either fixed and pinned, or an accepted difference pinned as a
contract. Fixed guards are not duplicated here (see test_eod_flush.py,
  test_sba_late_tick_parity.py, runtime/test_session_close.py).

Risks covered (per brief / plan Task 5 / DIVERGENCE.md):
1. no datetime.now() fallback in deterministic fill path
2. traded-bar freeze (mark_filled) gap
3. analytics path parity across backtest/paper/live
4. pending expiry/cost/sizing config explicitness
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from tradex_domain import OHLC, Candle, Equity, Price, Quantity, Quote, Timeframe
from tradex_domain.enums import OrderSide, OrderType
from tradex_domain.execution import OrderRequest
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_reactive.bus import ReactiveBus
from tradex_replay.backtest import BacktestEngine
from tradex_runtime.bar_aggregator import wire_bar_aggregation
from tradex_runtime.session_impl import TradingSession
from tradex_strategy import ReactiveStrategyEngine
from tradex_strategy.extensions.strategies.sma_cross import SmaCrossStrategy
from trading.tests.risk_support import app_config

IST = __import__("zoneinfo").ZoneInfo("Asia/Kolkata")
INSTRUMENT = Equity.of("NSE", "RELIANCE")


def _stamp(hms: str) -> datetime:
    hour, minute, second = (int(part) for part in hms.split(":"))
    return datetime(2026, 9, 24, hour, minute, second, tzinfo=IST)


def _quote(ts: datetime, ltp: str) -> Quote:
    return Quote(
        instrument=INSTRUMENT,
        ltp=Price(value=Decimal(ltp)),
        volume=Quantity(value=Decimal("1000")),
        timestamp=ts,
        exchange="NSE",
        provider="sim",
    )


def _bars(n: int = 100) -> list[Candle]:
    bars: list[Candle] = []
    price = 100.0
    for i in range(n):
        price += (i % 5) - 2
        p = Price(value=Decimal(str(round(price, 2))))
        bars.append(
            Candle(
                instrument=INSTRUMENT,
                timeframe=Timeframe.M1,
                ohlc=OHLC(open=p, high=p, low=p, close=p),
                volume=Quantity(value=Decimal("1000")),
                timestamp=datetime(2026, 8, 5, 9, 15, tzinfo=UTC) + timedelta(minutes=i),
            )
        )
    return bars


# ---------------------------------------------------------------------------
# Risk 1: no datetime.now() fallback in deterministic fill path
# Fixed in Task 6: deterministic fill sources require reference_timestamp or an
# injected clock; wall-clock fallback is no longer silent.
# ---------------------------------------------------------------------------


class TestDeterministicFillTimestamp:
    def test_simulated_fill_source_rejects_missing_reference_timestamp(self) -> None:
        """A deterministic fill must not silently stamp wall-clock time.

        Backtest/replay construct SimulatedFillSource with defaults; a request
        missing reference_timestamp must fail loudly rather than falling back to
        wall clock.
        """
        source = SimulatedFillSource()  # deterministic default construction
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("1")),
            order_type=OrderType.MARKET,
            price=Price(value=Decimal("100")),
            # reference_timestamp intentionally omitted
        )
        with pytest.raises(ValueError, match="reference_timestamp|deterministic"):
            source.submit(request)

    def test_simulated_fill_source_uses_reference_timestamp_when_present(self) -> None:
        ref = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
        source = SimulatedFillSource()
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("1")),
            order_type=OrderType.MARKET,
            price=Price(value=Decimal("100")),
            reference_timestamp=ref,
        )
        _order, fill = source.submit(request)
        assert fill is not None
        assert fill.timestamp == ref

    def test_fill_model_deterministic_path_has_no_wall_clock_fallback(self) -> None:
        from tradex_execution.fill_model import FillModel

        model = FillModel()  # deterministic default: no silent wall-clock fallback
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("1")),
            order_type=OrderType.MARKET,
            price=Price(value=Decimal("100")),
        )
        with pytest.raises(ValueError, match="reference_timestamp|deterministic|clock"):
            model.fill_timestamp(request)

    def test_paper_book_fill_source_uses_injected_clock(self) -> None:
        from tradex_runtime.paper_book_fill_source import PaperBookFillSource

        fixed = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
        source = PaperBookFillSource(clock=lambda: fixed)
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("1")),
            order_type=OrderType.MARKET,
            price=Price(value=Decimal("100")),
            # reference_timestamp intentionally omitted
        )
        _order, fill = source.submit(request)
        assert fill is not None
        assert fill.timestamp == fixed

    def test_paper_book_fill_source_prefers_reference_timestamp_over_clock(self) -> None:
        from tradex_runtime.paper_book_fill_source import PaperBookFillSource

        ref = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
        source = PaperBookFillSource(clock=lambda: datetime(2026, 8, 5, 9, 20, tzinfo=UTC))
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("1")),
            order_type=OrderType.MARKET,
            price=Price(value=Decimal("100")),
            reference_timestamp=ref,
        )
        _order, fill = source.submit(request)
        assert fill is not None
        assert fill.timestamp == ref

    def test_paper_book_fill_source_rejects_missing_timestamp_and_clock(self) -> None:
        from tradex_runtime.paper_book_fill_source import PaperBookFillSource

        # In-session clock lets the broker fill; clearing the source clock
        # exercises the no-silent-wall-clock-fallback timestamp contract.
        source = PaperBookFillSource(clock=lambda: datetime(2026, 8, 5, 9, 15, tzinfo=UTC))
        source._clock = None
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("1")),
            order_type=OrderType.MARKET,
            price=Price(value=Decimal("100")),
        )
        with pytest.raises(ValueError, match="reference_timestamp|clock"):
            source.submit(request)


# ---------------------------------------------------------------------------
# Risk 2: traded-bar freeze (mark_filled) gap
# DIVERGENCE.md: "Traded-bar freeze — ..." production never calls mark_filled.
# ---------------------------------------------------------------------------


class TestTradedBarFreeze:
    def _revisions(self, *, fill: bool) -> list:
        from unittest.mock import MagicMock

        from tradex_domain.events import BarRevised, OrderFilled
        from tradex_domain.execution import Fill
        from tradex_domain.value_objects import OrderId
        from tradex_market_data.feed.service import FeedService

        wall = [1000.0]
        bus = ReactiveBus()
        aggregator = wire_bar_aggregation(bus, [INSTRUMENT], now=lambda: wall[0])
        # The same call boot makes (runtime/startup.py).
        FeedService(broker=MagicMock(), bus=bus).bind_bar_aggregator(aggregator)
        revisions: list[BarRevised] = []
        bus.of_type(BarRevised).subscribe(revisions.append)
        try:
            bus.publish(_quote(_stamp("10:15:05"), "100.00"))
            bus.publish(_quote(_stamp("10:16:05"), "101.00"))  # closes 10:15
            if fill:
                bus.publish(
                    OrderFilled(
                        fill=Fill(
                            order_id=OrderId("o1"),
                            instrument=INSTRUMENT,
                            side=OrderSide.BUY,
                            quantity=Quantity(value=Decimal("1")),
                            price=Price(value=Decimal("101")),
                            timestamp=_stamp("10:16:06"),
                        )
                    )
                )
            wall[0] += 5
            bus.publish(_quote(_stamp("10:15:30"), "103.00"))  # late print
        finally:
            aggregator.dispose()
        return revisions

    def test_filled_bar_is_frozen_in_runtime_wiring(self) -> None:
        """A booked fill freezes its bar; a late tick no longer revises it."""
        assert self._revisions(fill=False), "control: an unfilled bar is revisable"
        assert self._revisions(fill=True) == []

    def test_boot_binds_the_freeze(self) -> None:
        """Boot is the production caller: without this line the freeze is dead."""
        import inspect

        from tradex_runtime import startup

        assert "market_feed.bind_bar_aggregator(bar_aggregator)" in inspect.getsource(startup)


# ---------------------------------------------------------------------------
# Risk 3: analytics path parity across backtest/paper/live
# DIVERGENCE.md: "Indicator path fork — ..." wiring exists for paper.
# This characterizes remaining parity expectations without duplicating
# test_paper_live_analytics_wiring.py.
# ---------------------------------------------------------------------------


class TestAnalyticsPathParity:
    def test_paper_and_backtest_sma_signals_match_on_identical_bars(self) -> None:
        """Non-duplicate guard: same SMA strategy over same bars gives same signal count.

        test_paper_live_analytics_wiring.py already asserts this; this test pins the
        observable parity contract name and keeps the risk visible in this file's scope.
        """
        bars = _bars(100)
        bt = SmaCrossStrategy("sma_bt", INSTRUMENT)
        result = BacktestEngine(
            fill_source=None,
            fee_calculator=None,
            sizer=None,
            initial_capital=Decimal("100000"),
            corporate_actions=None,
            risk_manager=None,
        ).run(bt, list(bars))

        bus = ReactiveBus()
        session = TradingSession.paper(config=app_config(), bus=bus)
        paper = SmaCrossStrategy("sma_paper", INSTRUMENT)
        engine = ReactiveStrategyEngine(session.bus, session.engine.submit)
        engine.register(paper)
        try:
            for candle in bars:
                bus.publish(candle)
        finally:
            engine.dispose_all()
            session.stop()

        assert len(paper.signals) == len(result.trades)

    def test_every_mode_gets_the_same_indicator_runtime(self) -> None:
        """Live cannot fork the indicator path: there is one construction site.

        ``build_pipeline`` is the only place a strategy engine is built, both
        boot and the backtest call it, and it supplies ``AnalyticsRuntime``
        whenever the caller passes none. No mode can reach a strategy with
        ``analytics=None``.
        """
        import inspect

        from tradex_application import pipeline
        from tradex_replay import backtest
        from tradex_runtime import startup

        source = inspect.getsource(pipeline.build_pipeline)
        assert "if analytics is None:" in source
        assert "analytics = AnalyticsRuntime()" in source
        assert source.count("ReactiveStrategyEngine(") == 1
        for module in (startup, backtest):
            text = inspect.getsource(module)
            assert "build_pipeline(" in text
            assert "ReactiveStrategyEngine(" not in text


# ---------------------------------------------------------------------------
# Risk 4: pending expiry/cost/sizing config explicitness
# DIVERGENCE.md rows 12,13,14,16. These are known mode differences; the risk is
# that they are implicit rather than explicit typed config.
# ---------------------------------------------------------------------------


class TestConfigExplicitness:
    def test_pending_expiry_is_explicit_in_execution_config(self) -> None:
        from tradex_config.schema import ExecutionConfig

        cfg = ExecutionConfig()
        # Explicit field exists and has a documented default (not silent magic).
        assert hasattr(cfg, "pending_max_age_bars")
        assert cfg.pending_max_age_bars == 3

    def test_backtest_allows_immortal_pending_orders_by_default(self) -> None:
        """Characterize current backtest default: pending_max_age_bars effectively 0/disabled.

        DIVERGENCE.md 'Pending expiry — backtest 0 (immortal) vs paper/live
        pending_max_age_bars=3': this test documents current behavior; it is not a
        parity assertion.
        """
        # BacktestEngine/ReactiveStrategyEngine default pending_max_age_bars is 0.
        bus = ReactiveBus()
        engine = ReactiveStrategyEngine(bus, submit=lambda r: None)
        # ReactiveStrategyEngine defaults to 0 (no expiry) unless configured.
        assert engine._pending_max_age_bars == 0

    def test_pending_expiry_is_named_per_mode(self) -> None:
        """Accepted difference, stated in one type: backtest 0, paper/live config.

        A backtest order waits for the next bar of a finite tape, so it cannot
        go stale; a live one can, so it expires after ``pending_max_age_bars``.
        """
        import inspect

        from tradex_application.pipeline import ExecutionKnobs
        from tradex_config.schema import ExecutionConfig
        from tradex_runtime import startup

        assert ExecutionKnobs.backtest().pending_max_age_bars == 0
        assert ExecutionConfig().pending_max_age_bars == 3
        assert (
            "pending_max_age_bars=cfg.execution.pending_max_age_bars"
            in inspect.getsource(startup)
        )

    def test_fees_enabled_is_explicit_in_execution_config(self) -> None:
        from tradex_config.schema import ExecutionConfig

        cfg = ExecutionConfig()
        assert cfg.fees_enabled is True

    def test_backtest_charges_fees_without_being_asked(self) -> None:
        """A backtest given no calculator still gets the schedule calculator."""
        import inspect

        assert "fees=self._fee_calculator or FeeCalculator()" in inspect.getsource(
            BacktestEngine
        )

    def test_backtest_cash_is_gated_like_paper(self) -> None:
        """One engine construction, and it never allows negative cash."""
        import inspect

        from tradex_application import pipeline

        source = inspect.getsource(pipeline.build_pipeline)
        assert "allow_negative_cash=False" in source
        assert "allow_negative_cash=True" not in source


class TestReplayNeverTrades:
    def test_replay_modules_cannot_reach_the_execution_engine(self) -> None:
        """Replay feeds charts. It imports nothing that can place an order."""
        import ast
        import inspect

        from tradex_replay import synthetic_ticks
        from tradex_runtime import replay_controller

        for module in (replay_controller, synthetic_ticks):
            for node in ast.walk(ast.parse(inspect.getsource(module))):
                names = (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else []
                )
                for name in names:
                    assert not name.startswith(
                        ("tradex_execution", "tradex_brokers", "tradex_strategy")
                    ), f"{module.__name__} imports {name}"


class TestPaperSessionGate:
    """Accepted difference: paper fills only in session; a backtest is exempt.

    A backtest's bars are historical, so they are in session by construction.
    Paper runs on a clock, so the gate is its own explicit switch.
    """

    def test_paper_refuses_a_fill_outside_the_session(self) -> None:
        from tradex_brokers.paper.adapter import PaperBroker
        from tradex_domain.errors import OrderRejectedError

        sunday = datetime(2026, 9, 27, 3, 0, tzinfo=IST)
        with pytest.raises(OrderRejectedError, match="market closed"):
            PaperBroker(clock=lambda: sunday)._require_market_session()

    def test_paper_refuses_a_fill_on_a_2027_exchange_holiday(self) -> None:
        from tradex_brokers.paper.adapter import PaperBroker
        from tradex_domain.errors import OrderRejectedError

        id_ul_fitr = datetime(2027, 3, 10, 10, 15, tzinfo=IST)  # Wednesday
        with pytest.raises(OrderRejectedError, match="market closed"):
            PaperBroker(clock=lambda: id_ul_fitr)._require_market_session()

    def test_paper_fills_in_session_and_the_switch_turns_the_gate_off(self) -> None:
        from tradex_brokers.paper.adapter import PaperBroker

        sunday = datetime(2026, 9, 27, 3, 0, tzinfo=IST)
        PaperBroker(clock=lambda: _stamp("10:15:00"))._require_market_session()
        PaperBroker(clock=lambda: sunday, enforce_session=False)._require_market_session()


class TestPerBarOrdering:
    """Accepted difference: where the pre-strategy steps run in push mode.

    ``Pipeline.step`` (backtest) sets the clock, applies corporate actions and
    advances volume-capped resting orders *before* strategies see the bar.
    ``Pipeline._on_candle_push`` (paper) runs the same three *after* them, and
    live skips them (no protective model). That changes nothing today because
    boot turns all three off. This test fails the day one is turned on, which
    is the day the ordering has to be fixed first.
    """

    def test_boot_leaves_the_order_sensitive_steps_off(self) -> None:
        import inspect

        from tradex_application.pipeline import ExecutionKnobs
        from tradex_domain.clocks import LiveClock
        from tradex_runtime import startup

        source = inspect.getsource(startup)
        assert "corporate_actions=None," in source
        assert "partial_fills" not in source
        assert ExecutionKnobs().partial_fills is False
        # The wall clock cannot be set, so "set the clock late" is a no-op.
        assert not hasattr(LiveClock(), "set")
        assert LiveClock().advance(datetime(2026, 9, 24, tzinfo=UTC)) is None

    def test_the_two_paths_still_differ_in_order(self) -> None:
        """If these orders converge, delete this class and the ledger row."""
        import inspect

        from tradex_application.pipeline import Pipeline

        step = inspect.getsource(Pipeline.step)
        flush = step.index("flush_remainder(event)")
        # The warm-up branch publishes earlier; the traded path is flush, then publish.
        publish = step.index("self.bus.publish(event)", flush)
        assert flush < publish < step.index("maybe_exit(event)")
        push = inspect.getsource(Pipeline._on_candle_push)
        assert "publish" not in push  # runs as a subscriber, after strategies

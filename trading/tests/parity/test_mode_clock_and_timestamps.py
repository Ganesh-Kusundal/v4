"""Characterization: remaining clock/parity risks (Task 5).

These tests name risks that are real and not yet fully fixed. They are honest:
- a risk that is still present is expressed as xfail with a clear reason, or as
  a red test that describes the desired contract (never fake green).
- fixed guards are not duplicated here (see test_eod_flush.py,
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

from tradex_domain import Candle, Equity, OHLC, Price, Quantity, Quote, Timeframe
from tradex_domain.enums import OrderSide, OrderType
from tradex_domain.execution import OrderRequest
from tradex_domain.value_objects import Money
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


class TestTradedBarFreezeGap:
    @pytest.mark.xfail(
        strict=True,
        reason=(
            "CHARACTERIZATION ONLY — NOT a ready-to-flip wiring test. "
            "Production never calls mark_filled, so a fill booked on a bar does not "
            "freeze it from late-tick revision. This test does NOT book a fill and "
            "does NOT call mark_filled; wiring mark_filled in production alone will "
            "not turn it green. Task 6/follow-up must replace with a wiring-level "
            "test that books a fill -> marks/freeze the traded bar -> asserts a late "
            "tick does not revise it. See DIVERGENCE.md 'Traded-bar freeze' row, "
            "audit A4/D-3."
        ),
    )
    def test_filled_bar_is_frozen_in_runtime_wiring(self) -> None:
        """Characterization contract (xfail): traded bar freeze is not wired.

        INTENT: name the desired contract — a bar with a booked fill must not be
        revised by a late tick.

        IMPORTANT: This is NOT a ready-to-flip wiring test. The body deliberately
        does not book a fill and does not call aggregator.mark_filled(...). It only
        characterizes the missing production wiring. Making production wire
        mark_filled will NOT make this test pass by itself.

        Task 6/follow-up replacement: write a wiring-level test that (1) books a
        fill through the production/runtime path, (2) observes the traded bar being
        marked frozen, and (3) asserts a late tick does not produce BarRevised.
        """
        bus = ReactiveBus()
        aggregator = wire_bar_aggregation(bus, [INSTRUMENT], now=lambda: 0.0)
        from tradex_domain.events import BarRevised

        revisions: list[BarRevised] = []
        bars: list[Candle] = []
        bus.of_type(BarRevised).subscribe(revisions.append)
        bus.of_type(Candle).subscribe(bars.append)

        # Characterization placeholder: no fill is booked and no mark_filled call
        # is made. This hook exists only to make the missing wiring visible.
        def on_bar(candle: Candle) -> None:
            # Production gap: no code path calls aggregator.mark_filled(candle/frame).
            # Desired: the composition root marks the bar when a fill is booked.
            # Deliberately omitted here — this is not a wiring test.
            pass

        bus.of_type(Candle).subscribe(on_bar)
        try:
            bus.publish(_quote(_stamp("10:15:00"), "100.00"))
            bus.publish(_quote(_stamp("10:16:00"), "101.00"))  # closes 10:15
            assert any(c.ohlc.close.value == Decimal("100.00") for c in bars)

            # Characterization only: we describe the desired state ("fill was booked
            # on 10:15 bar") but do NOT actually book/freeze it. Because mark_filled
            # is never called, a late tick currently revises the bar; the assertion
            # below captures the desired contract and therefore xfails.
            bus.publish(_quote(_stamp("10:15:30"), "103.00"))

            # Desired contract: traded bar is frozen, no revision.
            # This fails today because the setup never froze the bar — intentional.
            assert not revisions, (
                "Traded bar was revised after fill - mark_filled wiring gap. "
                f"revisions={revisions!r}"
            )
        finally:
            aggregator.dispose()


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

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "Analytics path parity across backtest/paper/live is not fully explicit. "
            "Live mode boot wiring and analytics-source parity should be characterized "
            "with the same fixture; live boot requires broker seams not exercised here. "
            "See DIVERGENCE.md 'Indicator path fork — ...' / analytics parity risk "
            "in plan Task 5."
        ),
    )
    def test_live_mode_analytics_wiring_matches_paper(self) -> None:
        """Live boot should wire analytics like paper/backtest for indicator strategies.

        This is a characterization placeholder: live boot requires broker/credentials
        seams; the desired contract is identical context.analytics availability.
        """
        raise AssertionError(
            "Live analytics wiring parity not yet characterized with a live boot seam"
        )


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

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "SCHEMA TBD — characterization only. Pending expiry semantics differ "
            "across modes (backtest immortal, paper/live configured). Config should "
            "make this explicit per mode or unify. The expected field name "
            "`pending_expiry_policy` is a design placeholder; update it when the "
            "spec/Task 6 decides the real schema. See DIVERGENCE.md "
            "'Pending expiry — backtest 0 (immortal) vs paper/live "
            "pending_max_age_bars=3'."
        ),
    )
    def test_pending_expiry_semantics_are_explicit_across_modes(self) -> None:
        """Desired contract (schema TBD): pending expiry policy is explicit in config.

        CHARACTERIZATION ONLY: the asserted field name `pending_expiry_policy` is a
        speculative placeholder, not a committed schema. When the spec/Task 6 picks
        the real field name/policy shape, update this test to match it. Keep the
        xfail strict until the chosen contract is implemented.
        """
        from tradex_config.schema import AppConfig

        # Desired contract: config carries an explicit policy, not just a bar count
        # that means different things in different modes.
        # SCHEMA TBD: `pending_expiry_policy` is a placeholder field name.
        cfg = AppConfig()
        assert hasattr(cfg.execution, "pending_expiry_policy")

    def test_fees_enabled_is_explicit_in_execution_config(self) -> None:
        from tradex_config.schema import ExecutionConfig

        cfg = ExecutionConfig()
        assert cfg.fees_enabled is True

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "SCHEMA TBD — characterization only. Cost model parity across modes is "
            "not fully explicit: backtest can run without FeeCalculator while "
            "paper/live are wired via fees_enabled; sizing defaults also differ. "
            "The expected field names `cfg.sizing` and `cfg.execution.cost_model` "
            "are design placeholders; update them when the spec/Task 6 decides the "
            "real schema. See DIVERGENCE.md 'Costs — net fees...' and "
            "'Sizer equity source — ...' (do not map by fragile row numbers)."
        ),
    )
    def test_cost_and_sizing_config_is_mode_explicit(self) -> None:
        """Desired contract (schema TBD): cost/sizing defaults are explicit in config.

        CHARACTERIZATION ONLY: `cfg.sizing` and `cfg.execution.cost_model` are
        speculative placeholder field names, not a committed schema. When the
        spec/Task 6 picks the real field names/policy shape, update this test to
        match it. Keep the xfail strict until the chosen contract is implemented.
        """
        from tradex_config.schema import AppConfig

        cfg = AppConfig()
        # Desired: explicit sizing/cost policy fields, not implicit constructor behavior.
        # SCHEMA TBD: `sizing` and `execution.cost_model` are placeholder field names.
        assert hasattr(cfg, "sizing")
        assert hasattr(cfg.execution, "cost_model")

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
# DIVERGENCE.md row 17; Task 6 owns the fix.
# ---------------------------------------------------------------------------


class TestDeterministicFillTimestamp:
    @pytest.mark.xfail(
        strict=True,
        reason=(
            "Task 6: deterministic fill sources must not fall back to wall-clock "
            "datetime.now(); require reference_timestamp or injected clock. "
            "See DIVERGENCE.md row 17 and plan Task 6."
        ),
    )
    def test_simulated_fill_source_rejects_missing_reference_timestamp(self) -> None:
        """A deterministic fill must not silently stamp wall-clock time.

        Backtest/replay construct SimulatedFillSource with defaults; a request
        missing reference_timestamp currently gets datetime.now(UTC). That makes
        fills non-reproducible and breaks deterministic replay.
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

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "Task 6: deterministic fill path must not fall back to datetime.now(). "
            "FillModel.fill_timestamp currently returns wall clock when "
            "reference_timestamp is absent and require_reference_timestamp is False."
        ),
    )
    def test_fill_model_deterministic_path_has_no_wall_clock_fallback(self) -> None:
        from tradex_execution.fill_model import FillModel

        model = FillModel()  # default: no clock, require_reference_timestamp False
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("1")),
            order_type=OrderType.MARKET,
            price=Price(value=Decimal("100")),
        )
        with pytest.raises(ValueError, match="reference_timestamp|deterministic|clock"):
            model.fill_timestamp(request)


# ---------------------------------------------------------------------------
# Risk 2: traded-bar freeze (mark_filled) gap
# DIVERGENCE.md row 10; production never calls mark_filled.
# ---------------------------------------------------------------------------


class TestTradedBarFreezeGap:
    @pytest.mark.xfail(
        strict=True,
        reason=(
            "mark_filled is not wired in production composition; a fill booked on a "
            "bar does not freeze it from late-tick revision. See DIVERGENCE.md row 10, "
            "audit A4/D-3. Wiring requires composition-root hook from fill to aggregator."
        ),
    )
    def test_filled_bar_is_frozen_in_runtime_wiring(self) -> None:
        """A bar with a booked fill must not be revised by a late tick.

        This characterizes the desired contract. Today nothing in production calls
        mark_filled, so late ticks can rewrite traded bars.
        """
        bus = ReactiveBus()
        aggregator = wire_bar_aggregation(bus, [INSTRUMENT], now=lambda: 0.0)
        from tradex_domain.events import BarRevised

        revisions: list[BarRevised] = []
        bars: list[Candle] = []
        bus.of_type(BarRevised).subscribe(revisions.append)
        bus.of_type(Candle).subscribe(bars.append)

        # A strategy that "fills" on the first closed bar by marking it filled.
        # In production, this mark_filled call is missing - that's the gap.
        def on_bar(candle: Candle) -> None:
            # Production gap: no code path calls aggregator.mark_filled(candle/frame).
            # Desired: the composition root marks the bar when a fill is booked.
            pass

        bus.of_type(Candle).subscribe(on_bar)
        try:
            bus.publish(_quote(_stamp("10:15:00"), "100.00"))
            bus.publish(_quote(_stamp("10:16:00"), "101.00"))  # closes 10:15
            assert any(c.ohlc.close.value == Decimal("100.00") for c in bars)

            # Simulate: fill was booked on 10:15 bar in production. The wiring gap
            # means mark_filled was never called. A late tick arrives.
            bus.publish(_quote(_stamp("10:15:30"), "103.00"))

            # Desired contract: traded bar is frozen, no revision.
            assert not revisions, (
                "Traded bar was revised after fill - mark_filled wiring gap. "
                f"revisions={revisions!r}"
            )
        finally:
            aggregator.dispose()


# ---------------------------------------------------------------------------
# Risk 3: analytics path parity across backtest/paper/live
# DIVERGENCE.md row 9 was indicator path fork; wiring exists for paper.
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
            "See DIVERGENCE.md row 9/analytics parity risk in plan Task 5."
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

        DIVERGENCE.md row 12: backtest 0 (immortal) vs paper/live pending_max_age_bars=3.
        This test documents current behavior; it is not a parity assertion.
        """
        # BacktestEngine/ReactiveStrategyEngine default pending_max_age_bars is 0.
        bus = ReactiveBus()
        engine = ReactiveStrategyEngine(bus, submit=lambda r: None)
        # ReactiveStrategyEngine defaults to 0 (no expiry) unless configured.
        assert engine._pending_max_age_bars == 0

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "Pending expiry semantics differ across modes (backtest immortal, "
            "paper/live configured). Config should make this explicit per mode or "
            "unify. See DIVERGENCE.md row 12."
        ),
    )
    def test_pending_expiry_semantics_are_explicit_across_modes(self) -> None:
        """Desired: mode config explicitly declares pending expiry policy; no silent divergence."""
        from tradex_config.schema import AppConfig, ExecutionConfig

        # Desired contract: config carries an explicit policy, not just a bar count
        # that means different things in different modes.
        cfg = AppConfig()
        assert hasattr(cfg.execution, "pending_expiry_policy")

    def test_fees_enabled_is_explicit_in_execution_config(self) -> None:
        from tradex_config.schema import ExecutionConfig

        cfg = ExecutionConfig()
        assert cfg.fees_enabled is True

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "Cost model parity across modes is not fully explicit. Backtest can run "
            "without FeeCalculator while paper/live are wired via fees_enabled; "
            "sizing/cost defaults differ. See DIVERGENCE.md rows 13,14,16."
        ),
    )
    def test_cost_and_sizing_config_is_mode_explicit(self) -> None:
        """Desired: cost/sizing defaults are explicit and mode-documented in config."""
        from tradex_config.schema import AppConfig

        cfg = AppConfig()
        # Desired: explicit sizing/cost policy fields, not implicit constructor behavior.
        assert hasattr(cfg, "sizing")
        assert hasattr(cfg.execution, "cost_model")

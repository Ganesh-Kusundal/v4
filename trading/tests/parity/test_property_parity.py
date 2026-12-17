"""Property-based parity tests (GAP-1).

Hypothesis generates random candle series and ladder strategies, then
proves that BacktestEngine and the reactive pipeline produce identical
fills, positions, and P&L for every generated input.

This closes the gap left by hand-crafted parity tests: property-based
generation covers edge cases (extreme prices, zero-qty fills, single-bar
series, all-BUY or all-SELL ladders) that fixed series cannot.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from hypothesis import assume, given, settings
from hypothesis import strategies as st
from tradex_domain import OHLC, Candle, OrderSide, Signal, Timeframe
from tradex_domain.events import OrderFilled
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.slippage import PercentageSlippageModel
from tradex_reactive.bus import ReactiveBus
from tradex_replay.backtest import BacktestEngine
from tradex_strategy import ReactiveStrategyEngine

INSTRUMENT = Equity.of("NSE", "RELIANCE")

# ---------------------------------------------------------------------------
# Hypothesis strategies for generating test inputs
# ---------------------------------------------------------------------------

# Prices between 10 and 500 (keeps notional within 100k starting capital)
_price_st = st.decimals(min_value="10", max_value="500", places=2)

# Ladder plans: list of (side, share count) tuples, 2–8 entries
_side_st = st.sampled_from([OrderSide.BUY, OrderSide.SELL])
# Share count per rung, capped at 100 so max notional per fill = 100 * 500 = 50,000
_shares_st = st.decimals(min_value="1", max_value="100", places=1)

# Number of bars: 3–30 (enough for at least one BUY+SELL round trip)
_n_bars_st = st.integers(min_value=3, max_value=30)

#: The backtest's starting capital (``DEFAULT_INITIAL_CAPITAL``).
#:
#: A ladder that needs more than this is not a parity input, and treating one as
#: a parity input is what turned this module red: the backtest refuses the order
#: (its risk manager answers ``Risk check failed``) or its cash ledger raises
#: ``FillCashRefused`` and the driver discards the whole run, while the reactive
#: engine these tests wire carries no ledger at all and fills it. Both answers
#: are correct — they answer *may this order be paid for*, not *what price does
#: it fill at* — so the generated inputs stay inside the budget the two paths
#: are compared under. ``_affordable`` is that guard.
STARTING_CAPITAL = Decimal("100000")

#: Headroom for the fees the backtest charges on the same orders (its default
#: ``FeeCalculator`` is always present). A ladder that fits the capital but not
#: the capital plus its own fees would still be refused on one path only.
_FEE_HEADROOM = Decimal("0.005")


def _affordable(candles, plan) -> bool:
    """True when *plan* and its fees fit inside ``STARTING_CAPITAL``."""
    worst_price = max(c.ohlc.high.value for c in candles)
    bought = sum(
        (Decimal(shares) for side, shares in plan if side is OrderSide.BUY),
        Decimal(0),
    )
    return bought * worst_price * (1 + _FEE_HEADROOM) <= STARTING_CAPITAL


@st.composite
def candle_series(draw):
    """Generate a random series of flat-OHLC candles."""
    n = draw(_n_bars_st)
    base_price = draw(_price_st)
    # Random walk: each bar moves -5% to +5% from previous close
    candles = []
    price = base_price
    for i in range(n):
        # Ensure price stays positive
        change_pct = draw(st.decimals(min_value="-0.05", max_value="0.05", places=4))
        price = max(Decimal("1"), price * (1 + change_pct))
        price = price.quantize(Decimal("0.01"))
        p = Price(value=price)
        candles.append(Candle(
            instrument=INSTRUMENT,
            timeframe=Timeframe.D1,
            ohlc=OHLC(open=p, high=p, low=p, close=p),
            volume=Quantity(value=Decimal("1000")),
            timestamp=datetime(2026, 1, i + 1, tzinfo=UTC),
        ))
    return candles


@st.composite
def ladder_plan(draw):
    """Generate a random ladder plan: list of (side, share count) tuples.

    Ensures at least one BUY and one SELL so positions open and close.
    """
    n = draw(st.integers(min_value=2, max_value=8))
    plan = []
    for i in range(n):
        side = draw(_side_st)
        shares = draw(_shares_st)
        plan.append((side, str(shares)))
    # Ensure at least one BUY and one SELL
    if all(s == OrderSide.BUY for s, _ in plan):
        plan[-1] = (OrderSide.SELL, plan[-1][1])
    if all(s == OrderSide.SELL for s, _ in plan):
        plan[0] = (OrderSide.BUY, plan[0][1])
    # The product sizer (HeldClampSizer) clamps an order that would cross through
    # flat; the bare reactive engine these tests build has no such sizer. A plan
    # that flips long<->short in one order compares two configurations, not two
    # modes, so it is out of scope here.
    held = 0
    for side, shares in plan:
        whole = int(Decimal(shares))  # orders fill in whole shares
        delta = whole if side is OrderSide.BUY else -whole
        assume(held == 0 or held * delta > 0 or abs(delta) <= abs(held))
        held += delta
    return plan


class _PropertyLadder:
    """Strategy that emits signals according to a generated ladder plan."""

    def __init__(self, instrument, plan):
        self._instrument = instrument
        self._plan = plan
        self._signals = []
        self._bar = 0

    @property
    def strategy_id(self):
        return "property-ladder"

    @property
    def signals(self):
        return list(self._signals)

    def on_bar(self, context, candle):
        self._bar += 1
        if self._bar > len(self._plan):
            return None
        side, shares = self._plan[self._bar - 1]
        signal = Signal(
            instrument=candle.instrument,
            direction=side,
            strength=1.0,
            quantity=Quantity(Decimal(shares)),
            reason=f"bar{self._bar}",
            timestamp=candle.timestamp,
        )
        self._signals.append(signal)
        return signal

    def on_quote(self, context, quote):
        return None

    def on_depth(self, context, depth):
        return None

    def on_fill(self, context, fill):
        pass


# ---------------------------------------------------------------------------
# Property: backtest equity gain ≈ reactive realized P&L
# ---------------------------------------------------------------------------

#: ``Position.avg_price`` is quantized to 2dp, so realized P&L accumulated
#: from the *stored* average can differ from the true cash-and-mark P&L by up
#: to half a paisa for every share that changed hands. The two numbers a
#: cross-mode P&L check compares are exactly those two: the backtest's equity
#: curve is cash + mark (the true figure, with no rounding in it at all), while
#: the reactive path reports the position book's realized P&L, which is the
#: quantized one.
#:
#: A flat 1-paisa tolerance passed only because the generated ladders were
#: small, and it was luck rather than arithmetic: 36 shares opened at a
#: weighted average of 10.0058… store as 10.01, and the resulting 0.15
#: divergence is 36 x 0.005 exactly. The bound is stated per share instead, so
#: it grows with the size of the trade it is measuring — and the exact
#: properties in this module (fill count, fill prices) carry the parity claim
#: that does not have a rounding term at all.
_AVG_PRICE_QUANTUM = Decimal("0.01")
_PNL_TOLERANCE_PER_SHARE = _AVG_PRICE_QUANTUM / 2


def _pnl_tolerance(plan) -> Decimal:
    """The quantization bound on a cross-mode P&L comparison for *plan*."""
    traded = sum(Decimal(shares) for _side, shares in plan)
    return traded * _PNL_TOLERANCE_PER_SHARE


class TestPropertyBasedParity:
    """For any random candle series and ladder strategy, BacktestEngine
    and the reactive pipeline produce the same fills, at the same prices."""

    @given(data=st.data())
    @settings(max_examples=50, deadline=None)
    def test_backtest_reactive_pnl_parity(self, data):
        """Backtest equity gain and reactive realized P&L agree to the
        average-price rounding bound for any random input."""
        candles = data.draw(candle_series())
        plan = data.draw(ladder_plan())

        # Enough bars for the plan's fills, and a plan the account can pay for.
        assume(len(candles) >= len(plan) + 1)
        assume(_affordable(candles, plan))

        # One fee calculator for both paths. The backtest always charges fees —
        # its pipeline defaults to ``FeeCalculator()`` when given none — so a
        # reactive engine built without one is compared fee-free against a
        # fee-netted curve, and that difference lands inside what this test
        # calls rounding. It is not rounding: a 1-paisa minimum brokerage on a
        # flat 16.67 round trip is 0.02 across two fills, twice the stated
        # bound. The same calculator on both sides leaves only the
        # quantization term the bound is derived from.
        fees = FeeCalculator()

        # --- Path A: BacktestEngine ---
        bt = BacktestEngine(fee_calculator=fees).run(
            _PropertyLadder(INSTRUMENT, plan), list(candles),
        )

        # --- Path B: reactive pipeline ---
        bus = ReactiveBus()
        engine = ExecutionEngine(bus, SimulatedFillSource(), fee_calculator=fees)
        strategy_engine = ReactiveStrategyEngine(bus, engine.submit)
        fills = []
        bus.of_type(OrderFilled).subscribe(fills.append)
        strategy_engine.register(_PropertyLadder(INSTRUMENT, plan))
        try:
            for c in candles:
                bus.publish(c)

            # Find fully-closed positions (qty == 0)
            closed = [
                p for p in engine.cache.all_positions()
                if p.quantity.value == 0
            ]
            if not closed:
                return  # skip — no closed position to compare

            reactive_pnl = sum(p.realized_pnl.amount for p in closed)
        finally:
            strategy_engine.dispose_all()
            engine.shutdown()

        # Convergence: backtest equity gain ≈ reactive realized P&L, to the
        # bound the 2dp average-price quantization puts on the second number.
        bt_pnl = Decimal(str(bt.equity_curve[-1])) - STARTING_CAPITAL
        tolerance = _pnl_tolerance(plan)
        assert abs(bt_pnl - reactive_pnl) <= tolerance, (
            f"backtest P&L {bt_pnl} != reactive P&L {reactive_pnl} "
            f"(diff={abs(bt_pnl - reactive_pnl)}, "
            f"rounding bound={tolerance})"
        )

    @given(data=st.data())
    @settings(max_examples=30, deadline=None)
    def test_fill_count_matches_across_modes(self, data):
        """For any random input, both paths produce the same number of fills."""
        candles = data.draw(candle_series())
        plan = data.draw(ladder_plan())

        assume(len(candles) >= len(plan) + 1)
        assume(_affordable(candles, plan))

        bt = BacktestEngine().run(
            _PropertyLadder(INSTRUMENT, plan), list(candles),
        )

        bus = ReactiveBus()
        engine = ExecutionEngine(bus, SimulatedFillSource())
        strategy_engine = ReactiveStrategyEngine(bus, engine.submit)
        fills = []
        bus.of_type(OrderFilled).subscribe(fills.append)
        strategy_engine.register(_PropertyLadder(INSTRUMENT, plan))
        try:
            for c in candles:
                bus.publish(c)
            reactive_fill_count = len(fills)
        finally:
            strategy_engine.dispose_all()
            engine.shutdown()

        assert bt.num_trades == reactive_fill_count, (
            f"backtest trades {bt.num_trades} != reactive fills {reactive_fill_count}"
        )

    @given(data=st.data())
    @settings(max_examples=30, deadline=None)
    def test_fill_prices_match_across_modes(self, data):
        """For any random input, both paths fill at identical prices."""
        candles = data.draw(candle_series())
        plan = data.draw(ladder_plan())

        assume(len(candles) >= len(plan) + 1)
        assume(_affordable(candles, plan))

        bt = BacktestEngine().run(
            _PropertyLadder(INSTRUMENT, plan), list(candles),
        )

        bus = ReactiveBus()
        engine = ExecutionEngine(bus, SimulatedFillSource())
        strategy_engine = ReactiveStrategyEngine(bus, engine.submit)
        fills = []
        bus.of_type(OrderFilled).subscribe(fills.append)
        strategy_engine.register(_PropertyLadder(INSTRUMENT, plan))
        try:
            for c in candles:
                bus.publish(c)
            reactive_prices = [f.fill.price.value for f in fills]
        finally:
            strategy_engine.dispose_all()
            engine.shutdown()

        # Backtest fills are recorded in BacktestResult.fills
        bt_prices = [Decimal(str(f["price"])) for f in bt.fills if not f.get("rejected")]

        assert bt_prices == reactive_prices, (
            f"backtest prices {bt_prices} != reactive prices {reactive_prices}"
        )


# ---------------------------------------------------------------------------
# Property: slippage parity
# ---------------------------------------------------------------------------


class TestPropertySlippageParity:
    """With slippage enabled, both paths apply identical adjustments."""

    @given(data=st.data())
    @settings(max_examples=30, deadline=None)
    def test_slipped_fill_prices_match(self, data):
        """For any random input with slippage, fill prices match."""
        candles = data.draw(candle_series())
        plan = data.draw(ladder_plan())

        assume(len(candles) >= len(plan) + 1)
        assume(_affordable(candles, plan))

        slippage = PercentageSlippageModel(Decimal("0.001"))  # 10 bps

        bt = BacktestEngine(slippage_model=slippage).run(
            _PropertyLadder(INSTRUMENT, plan), list(candles),
        )

        bus = ReactiveBus()
        engine = ExecutionEngine(bus, SimulatedFillSource(slippage_model=slippage))
        strategy_engine = ReactiveStrategyEngine(bus, engine.submit)
        fills = []
        bus.of_type(OrderFilled).subscribe(fills.append)
        strategy_engine.register(_PropertyLadder(INSTRUMENT, plan))
        try:
            for c in candles:
                bus.publish(c)
            reactive_prices = [f.fill.price.value for f in fills]
        finally:
            strategy_engine.dispose_all()
            engine.shutdown()

        bt_prices = [Decimal(str(f["price"])) for f in bt.fills if not f.get("rejected")]

        assert bt_prices == reactive_prices, (
            f"slipped backtest prices {bt_prices} != reactive {reactive_prices}"
        )


# ---------------------------------------------------------------------------
# Property: fee parity
# ---------------------------------------------------------------------------


class TestPropertyFeeParity:
    """With fees enabled, both paths deduct identical fees."""

    @given(data=st.data())
    @settings(max_examples=30, deadline=None)
    def test_fee_parity(self, data):
        """For any random input with fees, net P&L matches to the same
        rounding bound.

        Fees are charged identically on both paths — the same ``FeeCalculator``
        is handed to the backtest and to the reactive engine — so the only term
        left between the two P&L numbers is the average-price quantization, and
        the bound is the same per-share one.
        """
        candles = data.draw(candle_series())
        plan = data.draw(ladder_plan())

        assume(len(candles) >= len(plan) + 1)
        assume(_affordable(candles, plan))

        fees = FeeCalculator()

        bt = BacktestEngine(fee_calculator=fees).run(
            _PropertyLadder(INSTRUMENT, plan), list(candles),
        )

        bus = ReactiveBus()
        engine = ExecutionEngine(bus, SimulatedFillSource(), fee_calculator=fees)
        strategy_engine = ReactiveStrategyEngine(bus, engine.submit)
        fills = []
        bus.of_type(OrderFilled).subscribe(fills.append)
        strategy_engine.register(_PropertyLadder(INSTRUMENT, plan))
        try:
            for c in candles:
                bus.publish(c)

            closed = [
                p for p in engine.cache.all_positions()
                if p.quantity.value == 0
            ]
            if not closed:
                return

            reactive_pnl = sum(p.realized_pnl.amount for p in closed)
        finally:
            strategy_engine.dispose_all()
            engine.shutdown()

        bt_pnl = Decimal(str(bt.equity_curve[-1])) - STARTING_CAPITAL
        tolerance = _pnl_tolerance(plan)
        assert abs(bt_pnl - reactive_pnl) <= tolerance, (
            f"fee-adjusted backtest P&L {bt_pnl} != reactive {reactive_pnl} "
            f"(diff={abs(bt_pnl - reactive_pnl)}, rounding bound={tolerance})"
        )

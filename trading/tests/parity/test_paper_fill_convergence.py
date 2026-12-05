"""PaperFillSource / PaperBroker convergence test (GAP-3).

Documents and proves the convergence of the two paper fill paths for
the common case: MARKET orders with seeded LTP quotes.

**Intentional divergence (historical, GAP-3):**
- ``PaperFillSource`` fills at LTP from the reactive cache (used by
  the ``ExecutionEngine`` pipeline). It participates in the unified
  ``FillModel`` price resolution shared with backtest/replay.
- ``PaperBroker`` fills at LTP, limit price, or by walking a
  multi-level order book (used as a standalone ``BrokerAdapter``).
  It simulates broker-specific order-book mechanics. Its quote/book
  paths now also book execution prices (limit as a bound, clamped at
  the limit only when the quote is worse), so the LIMIT case below
  converges too; the limit price remains the fill only when no quote
  is seeded at all.

**Convergence:**
For MARKET orders with a seeded LTP quote, both paths fill at the
same price. This test proves that convergence.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from tradex_brokers.paper.adapter import PaperBroker
from tradex_domain import OrderSide
from tradex_domain.enums import OrderType
from tradex_domain.execution import OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.market import Quote
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.fill_sources import PaperFillSource
from tradex_execution.trading_cache import TradingCache

INSTRUMENT = Equity.of("NSE", "RELIANCE")


def _session_clock() -> datetime:
    """A pinned in-session instant (Wed 2026-07-15 10:30 IST).

    ``PaperBroker``'s session gate refuses fills outside 09:15-15:30 IST, so a
    fill test that inherits the host clock passes in the morning and fails
    every evening.
    """
    return datetime(2026, 7, 15, 10, 30)


class TestPaperFillConvergence:
    """PaperFillSource and PaperBroker fill at the same price for MARKET
    orders with seeded LTP quotes."""

    def test_market_order_fills_at_ltp_in_both_paths(self):
        """Both paths fill a MARKET BUY at the seeded LTP."""
        ltp = Price(value=Decimal("2500.50"))

        # Path A: PaperFillSource (reactive pipeline)
        cache = TradingCache()
        cache.update_quote(Quote(
            instrument=INSTRUMENT,
            ltp=ltp,
            bid=Price(value=Decimal("2500.00")),
            ask=Price(value=Decimal("2501.00")),
            timestamp=datetime(2026, 9, 1, tzinfo=UTC),
            exchange="NSE",
            provider="test",
        ))
        fill_source = PaperFillSource(cache=cache)
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Quantity(value=Decimal("10")),
        )
        _, fill_a = fill_source.submit(request)
        assert fill_a is not None
        price_a = fill_a.price.value

        # Path B: PaperBroker (standalone adapter)
        broker = PaperBroker(auto_fill=True, clock=_session_clock)
        broker.set_quote(INSTRUMENT, ltp=ltp)
        broker.submit_order(request)
        positions = broker.get_positions()
        assert len(positions) == 1
        price_b = positions[0].avg_price.value

        # Convergence: both fill at LTP
        assert price_a == price_b == ltp.value, (
            f"PaperFillSource={price_a}, PaperBroker={price_b}, LTP={ltp.value}"
        )

    def test_market_sell_fills_at_ltp_in_both_paths(self):
        """Both paths fill a MARKET SELL at the seeded LTP."""
        ltp = Price(value=Decimal("1500.75"))

        # Path A: PaperFillSource
        cache = TradingCache()
        cache.update_quote(Quote(
            instrument=INSTRUMENT,
            ltp=ltp,
            bid=Price(value=Decimal("1500.00")),
            ask=Price(value=Decimal("1501.50")),
            timestamp=datetime(2026, 9, 1, tzinfo=UTC),
            exchange="NSE",
            provider="test",
        ))
        fill_source = PaperFillSource(cache=cache)
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=Quantity(value=Decimal("5")),
        )
        _, fill_a = fill_source.submit(request)
        assert fill_a is not None
        price_a = fill_a.price.value

        # Path B: PaperBroker
        broker = PaperBroker(auto_fill=True, clock=_session_clock)
        broker.set_quote(INSTRUMENT, ltp=ltp)
        broker.submit_order(request)
        positions = broker.get_positions()
        assert len(positions) == 1
        price_b = positions[0].avg_price.value

        assert price_a == price_b == ltp.value

    def test_limit_order_converges_at_ltp_in_both_paths(self):
        """LIMIT orders converge at the quote: FillModel prefers the market
        price and only clamps worse-than-limit prices to the limit, and
        PaperBroker's quote path now mirrors that (execution-price booking;
        GAP-3 divergence closed for seeded quotes)."""
        limit = Price(value=Decimal("100"))
        ltp = Price(value=Decimal("99"))  # LTP below limit

        # PaperFillSource: FillModel resolves at LTP (market_price wins)
        cache = TradingCache()
        cache.update_quote(Quote(
            instrument=INSTRUMENT,
            ltp=ltp,
            bid=Price(value=Decimal("98.50")),
            ask=Price(value=Decimal("99.50")),
            timestamp=datetime(2026, 9, 1, tzinfo=UTC),
            exchange="NSE",
            provider="test",
        ))
        fill_source = PaperFillSource(cache=cache)
        request = OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(value=Decimal("10")),
            price=limit,
        )
        _, fill = fill_source.submit(request)
        assert fill is not None
        # PaperFillSource fills at LTP (99), not limit (100)
        assert fill.price.value == ltp.value

        # PaperBroker: quote path also fills at the quote (99); the limit
        # is a bound, not the fill price. (With no quote seeded it still
        # fills at the limit — brokers/tests/test_v3_port.py.)
        broker = PaperBroker(auto_fill=True, clock=_session_clock)
        broker.set_quote(INSTRUMENT, ltp=ltp)
        broker.submit_order(request)
        positions = broker.get_positions()
        assert len(positions) == 1
        assert positions[0].avg_price.value == ltp.value

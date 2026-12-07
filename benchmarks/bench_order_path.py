#!/usr/bin/env python3
"""Benchmark successful offline simulated submits using fixed, non-market inputs."""

from __future__ import annotations

import statistics
import time
from datetime import UTC, datetime
from decimal import Decimal

from tradex_domain import Equity, OrderRequest, OrderSide, OrderStatus, OrderType, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_reactive.bus import ReactiveBus


def bench(n: int = 1000) -> None:
    bus = ReactiveBus()
    try:
        engine = ExecutionEngine(bus=bus, fill_source=SimulatedFillSource())
        try:
            eq = Equity.of("NSE", "RELIANCE")
            req = OrderRequest(
                instrument=eq,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Quantity(Decimal("10")),
                price=Price(Decimal("100")),
                reference_timestamp=datetime(2026, 1, 1, tzinfo=UTC),
            )

            latencies: list[float] = []
            for _ in range(n):
                t0 = time.perf_counter()
                receipt = engine.submit(req)
                elapsed = time.perf_counter() - t0
                if receipt.status != OrderStatus.FILLED:
                    raise RuntimeError(
                        f"simulated submit did not fill: {receipt.status.value}: "
                        f"{receipt.message}"
                    )
                latencies.append(elapsed)

            # Verify the OMS outcome outside the timed submit path.
            quantity = sum(p.quantity.value for p in engine.cache.all_positions())
            if quantity != n * 10:
                raise RuntimeError(f"expected position quantity {n * 10}, got {quantity}")
            filled = sum(o.status == OrderStatus.FILLED for o in engine.all_orders())
            if filled != n:
                raise RuntimeError(f"expected {n} filled orders, got {filled}")
        finally:
            engine.shutdown()
    finally:
        bus.dispose()

    latencies.sort()
    print(f"bench_order_path: offline simulated engine.submit (n={n})")
    print(f"  median: {statistics.median(latencies) * 1e6:.1f} µs")
    print(f"  p95:    {latencies[int(n * 0.95)] * 1e6:.1f} µs")
    print(f"  max:    {max(latencies) * 1e6:.1f} µs")


if __name__ == "__main__":
    bench()

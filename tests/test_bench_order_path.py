"""Exercise the offline benchmark through the real execution engine."""

from decimal import Decimal

import pytest
from tradex_domain import Equity, OrderStatus
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource

from benchmarks import bench_order_path


@pytest.fixture
def benchmark_engines(monkeypatch):
    created = []

    def observe_engine(*args, **kwargs):
        # Retain real instances for outcome/lifecycle checks; do not stub submit.
        engine = ExecutionEngine(*args, **kwargs)
        created.append((engine, kwargs["bus"]))
        return engine

    monkeypatch.setattr(bench_order_path, "ExecutionEngine", observe_engine)
    try:
        yield created
    finally:
        for engine, bus in created:
            try:
                engine.shutdown()
            finally:
                bus.dispose()


@pytest.mark.parametrize("n, expected_quantity", [(1, Decimal("10")), (3, Decimal("30"))])
def test_benchmark_fills_every_order(n, expected_quantity, benchmark_engines, capsys):
    bench_order_path.bench(n=n)

    engine, bus = benchmark_engines[0]
    orders = engine.all_orders()
    assert len(orders) == n
    assert all(order.status == OrderStatus.FILLED for order in orders)
    position = engine.cache.get_position(Equity.of("NSE", "RELIANCE"))
    assert position is not None
    assert position.quantity.value == expected_quantity
    assert position.avg_price.value == Decimal("100")
    assert "median:" in capsys.readouterr().out
    assert engine.kill_switch
    with pytest.raises(RuntimeError, match="disposed bus"):
        bus.publish(object())


@pytest.mark.parametrize("reject_at", [1, 3])
def test_benchmark_rejection_raises_without_reporting_latency(
    reject_at, benchmark_engines, monkeypatch, capsys,
):
    class RejectingSource(SimulatedFillSource):
        attempts = 0

        def submit(self, request):
            self.attempts += 1
            if self.attempts == reject_at:
                raise ValueError("synthetic rejection")
            return super().submit(request)

    monkeypatch.setattr(bench_order_path, "SimulatedFillSource", RejectingSource)

    with pytest.raises(RuntimeError, match="synthetic rejection"):
        bench_order_path.bench(n=3)

    engine, bus = benchmark_engines[0]
    orders = engine.all_orders()
    assert len(orders) == reject_at
    assert sum(order.status == OrderStatus.FILLED for order in orders) == reject_at - 1
    assert sum(order.status == OrderStatus.REJECTED for order in orders) == 1
    assert capsys.readouterr().out == ""
    assert engine.kill_switch
    with pytest.raises(RuntimeError, match="disposed bus"):
        bus.publish(object())

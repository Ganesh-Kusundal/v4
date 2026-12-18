"""Tests for per-subscriber error isolation in ReactiveBus.subscribe()."""

from __future__ import annotations

from typing import Any

from tradex_reactive.bus import ReactiveBus


class _FakeCounter:
    def __init__(self) -> None:
        self.value = 0

    def inc(self) -> None:
        self.value += 1


class _FakeMetrics:
    def __init__(self) -> None:
        self.counters: dict[str, _FakeCounter] = {}

    def counter(self, name: str) -> _FakeCounter:
        if name not in self.counters:
            self.counters[name] = _FakeCounter()
        return self.counters[name]


def _raise_on_next(m: Any) -> None:
    del m
    raise RuntimeError("subscriber boom")


class TestSubscriberIsolation:
    def test_raising_subscriber_does_not_block_others(self) -> None:
        bus = ReactiveBus()
        received: list[Any] = []
        bus.subscribe(on_next=_raise_on_next)
        bus.subscribe(on_next=received.append)
        bus.publish("m1")
        bus.publish("m2")
        assert received == ["m1", "m2"]

    def test_publish_does_not_raise_with_raising_subscriber(self) -> None:
        bus = ReactiveBus()
        bus.subscribe(on_next=_raise_on_next)
        bus.publish("m")  # Should not raise

    def test_error_is_logged(self, caplog: Any) -> None:
        import logging

        bus = ReactiveBus()
        bus.subscribe(on_next=_raise_on_next)
        with caplog.at_level(logging.ERROR, logger="tradex_reactive.bus"):
            bus.publish("m")
        assert any("Subscriber error" in r.message for r in caplog.records)

    def test_subscriber_errors_counter_increments(self) -> None:
        metrics = _FakeMetrics()
        bus = ReactiveBus(metrics=metrics)
        bus.subscribe(on_next=_raise_on_next)
        bus.publish("m1")
        bus.publish("m2")
        assert metrics.counters["bus.messages.subscriber_errors"].value == 2

    def test_no_metrics_no_crash(self) -> None:
        bus = ReactiveBus()
        bus.subscribe(on_next=_raise_on_next)
        bus.publish("m")


class TestSubscriberErrorHook:
    """Money-path subscribers opt out of *silent* isolation via a hook.

    Default isolation (no hook) must stay unchanged: the error is logged,
    siblings are unaffected and the subscriber's own ``on_error`` is not
    invoked for a per-message ``on_next`` failure. With
    ``on_subscriber_error`` the hook receives the exception (non-terminally:
    later messages still deliver), so the engine's fill bridge can surface a
    refused fill as ``ErrorOccurred`` instead of losing it to a log line.
    """

    def test_hook_receives_raising_subscriber_error_and_sibling_survives(
        self,
    ) -> None:
        bus = ReactiveBus()
        received: list[Any] = []
        errors: list[Any] = []
        hook_errors: list[Any] = []
        bus.subscribe(
            on_next=_raise_on_next,
            on_error=errors.append,
            on_subscriber_error=hook_errors.append,
        )
        bus.subscribe(on_next=received.append)
        bus.publish("m1")
        bus.publish("m2")
        assert [str(e) for e in hook_errors] == ["subscriber boom"] * 2
        assert errors == []
        assert received == ["m1", "m2"]

    def test_of_type_hook_reaches_money_path_subscriber(self) -> None:
        bus = ReactiveBus()
        received: list[Any] = []
        hook_errors: list[Any] = []
        bus.of_type(str, on_subscriber_error=hook_errors.append).subscribe(
            on_next=_raise_on_next,
        )
        bus.of_type(str).subscribe(on_next=received.append)
        bus.publish("fill-1")
        assert [str(e) for e in hook_errors] == ["subscriber boom"]
        assert received == ["fill-1"]

    def test_default_isolation_does_not_call_on_error(self) -> None:
        bus = ReactiveBus()
        errors: list[Any] = []
        bus.subscribe(on_next=_raise_on_next, on_error=errors.append)
        bus.publish("m")
        assert errors == []

    def test_hook_failure_does_not_break_siblings_or_publish(self) -> None:
        bus = ReactiveBus()
        received: list[Any] = []

        def bad_hook(exc: BaseException) -> None:
            del exc
            raise RuntimeError("hook boom")

        bus.subscribe(on_next=_raise_on_next, on_subscriber_error=bad_hook)
        bus.subscribe(on_next=received.append)
        bus.publish("m")
        assert received == ["m"]

    def test_error_is_logged_with_traceback(self, caplog: Any) -> None:
        import logging

        bus = ReactiveBus()
        bus.subscribe(on_next=_raise_on_next)
        with caplog.at_level(logging.ERROR, logger="tradex_reactive.bus"):
            bus.publish("m")
        records = [r for r in caplog.records if "Subscriber error" in r.message]
        assert records
        assert records[0].exc_info is not None
        assert records[0].exc_info[0] is RuntimeError


class TestEngineFillBridgeErrorSurfacing:
    """The engine's fill subscription must surface a raising ``_apply_fill``.

    Regression: ``_isolate`` swallowed the raise, so no ``ErrorOccurred``
    was published and a refused venue fill vanished. The engine wires
    ``on_subscriber_error`` to publish ``ErrorOccurred``; removing that
    wiring drops the count below to zero.
    """

    def test_raising_apply_fill_publishes_error_occurred(self, monkeypatch: Any) -> None:
        from decimal import Decimal

        from tradex_domain.enums import OrderSide
        from tradex_domain.events import ErrorOccurred, OrderFilled
        from tradex_domain.execution import Fill
        from tradex_domain.instruments import Equity
        from tradex_domain.value_objects import OrderId, Price, Quantity
        from tradex_execution.engine import ExecutionEngine
        from tradex_execution.fill_sources import SimulatedFillSource

        def boom(self: Any, event: Any) -> None:
            del self, event
            raise RuntimeError("refused fill boom")

        monkeypatch.setattr(ExecutionEngine, "_apply_fill", boom)
        bus = ReactiveBus()
        ExecutionEngine(bus=bus, fill_source=SimulatedFillSource())
        errors: list[Any] = []
        bus.of_type(ErrorOccurred).subscribe(on_next=errors.append)
        fill = Fill(
            order_id=OrderId(value="oid-x"),
            instrument=Equity.of("NSE", "TEST"),
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal("1")),
            price=Price(value=Decimal("100")),
            fill_id="t1",
        )
        bus.publish(OrderFilled(fill=fill))
        bus.publish(OrderFilled(fill=fill))
        # Twice: the hook is non-terminal, so a second refused fill is
        # still surfaced instead of the subscription having died.
        assert [str(e.error) for e in errors] == ["refused fill boom"] * 2


class TestBackpressure:
    def test_backpressure_subscriber_no_crash(self) -> None:
        """Subscribe with on_backpressure does not raise NameError."""
        bus = ReactiveBus()
        received: list[str] = []
        bp_calls: list[str] = []

        bus.subscribe(
            on_next=received.append,
            max_queue_size=3,
            on_backpressure=bp_calls.append,
            subscriber_type="test_sub",
        )
        # Publish messages — must not crash
        for i in range(10):
            bus.publish(f"m{i}")

        # In synchronous mode the buffer drains within each publish(), so
        # backpressure may or may not trigger — the important thing is no crash.
        # C5: the subscriber is now actually capped at max_queue_size
        # cumulative deliveries; on_backpressure fires for each drop.
        assert len(received) == 3
        assert len(bp_calls) == 7

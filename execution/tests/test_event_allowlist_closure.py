"""R06: every DomainEvent subclass must append and replay through the allowlist."""
from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from tradex_domain import events as ev
from tradex_domain.enums import DayState, OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.execution import Fill, Order, OrderRequest, Position
from tradex_domain.instruments import Equity
from tradex_domain.research import (
    EconomicCorrection,
    PositionChange,
    Reservation,
    ReservationState,
)
from tradex_domain.value_objects import Money, OrderId, Price, Quantity
from tradex_execution.sqlite_event_store import SQLiteEventStore

TS = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
INST = Equity.of("NSE", "RELIANCE")
D = Decimal


def _order() -> Order:
    return Order(
        order_id=OrderId("o-1"), instrument=INST, side=OrderSide.BUY,
        order_type=OrderType.LIMIT, quantity=Quantity(D("10")),
        price=Price(D("100")), time_in_force=TimeInForce.DAY, status=OrderStatus.ACK,
    )


def _request() -> OrderRequest:
    return OrderRequest(
        instrument=INST, side=OrderSide.BUY, order_type=OrderType.LIMIT,
        quantity=Quantity(D("10")), price=Price(D("100")),
    )


def _reservation() -> Reservation:
    return Reservation(
        reservation_id="r1", intent_id="i1", account_id="a", binding_id="b",
        cash=Money(D("1000")), margin=Money(D("0")), stop_risk=Money(D("10")),
        remaining_quantity=D("10"), slot_instrument_id="NSE:RELIANCE",
        state=ReservationState.RESERVED, event_sequence=1, halt_epoch=0,
    )


def _bar_frame():
    bar = pytest.importorskip("tradex_runtime.bar_aggregator")
    return bar.BarFrame(
        instrument="NSE:RELIANCE", timeframe="1m", time=1, open=1.0, high=2.0,
        low=0.5, close=1.5, volume=3.0, closed=True,
    )


def _factories() -> dict[type, object]:
    fill = Fill(order_id=OrderId("o-1"), instrument=INST, side=OrderSide.BUY,
                quantity=Quantity(D("10")), price=Price(D("100")), timestamp=TS, fill_id="f1")
    pos = Position(instrument=INST, quantity=Quantity(D("10")), avg_price=Price(D("100")),
                   realized_pnl=Money(D("0")), unrealized_pnl=Money(D("0")))
    res = _reservation()
    return {
        ev.OrderPlaced: lambda: ev.OrderPlaced(order=_order(), timestamp=TS),
        ev.OrderFilled: lambda: ev.OrderFilled(fill=fill, fee_amount=D("1"), timestamp=TS),
        ev.OrderRejected: lambda: ev.OrderRejected(order=_order(), reason="x", timestamp=TS),
        ev.PositionUpdated: lambda: ev.PositionUpdated(position=pos, quote=None, timestamp=TS),
        ev.ErrorOccurred: lambda: ev.ErrorOccurred(error=ValueError("boom"), timestamp=TS),
        ev.OrderCancelled: lambda: ev.OrderCancelled(order=_order(), timestamp=TS),
        ev.OrderModified: lambda: ev.OrderModified(order=_order(), timestamp=TS),
        ev.PlaceOrderCommand: lambda: ev.PlaceOrderCommand(request=_request(), timestamp=TS),
        ev.StaleFeed: lambda: ev.StaleFeed(instrument=INST, age_seconds=1.0, timestamp=TS),
        ev.FeedGapDetected: lambda: ev.FeedGapDetected(instrument=INST, timestamp=TS),
        ev.FeedRecovered: lambda: ev.FeedRecovered(instruments=("a",), timestamp=TS),
        ev.KillSwitchTripped: lambda: ev.KillSwitchTripped(reason="halt", timestamp=TS),
        ev.KillSwitchReset: lambda: ev.KillSwitchReset(timestamp=TS),
        ev.LiveOrdersArmed: lambda: ev.LiveOrdersArmed(timestamp=TS),
        ev.LiveOrdersDisarmed: lambda: ev.LiveOrdersDisarmed(timestamp=TS),
        ev.RiskDecision: lambda: ev.RiskDecision(request=_request(), timestamp=TS),
        ev.BrokerOrderRequested: lambda: ev.BrokerOrderRequested(request=_request(), timestamp=TS),
        ev.BrokerOrderAcknowledged: lambda: ev.BrokerOrderAcknowledged(
            order=_order(), timestamp=TS
        ),
        ev.CancelRequested: lambda: ev.CancelRequested(order_id="o-1", timestamp=TS),
        ev.UnknownSubmission: lambda: ev.UnknownSubmission(request=_request(), timestamp=TS),
        ev.ReconciliationResult: lambda: ev.ReconciliationResult(timestamp=TS),
        ev.CashAccountInitialized: lambda: ev.CashAccountInitialized(amount=D("5"), timestamp=TS),
        ev.CashReconciled: lambda: ev.CashReconciled(previous=D("1"), amount=D("2"), timestamp=TS),
        ev.BarRevised: lambda: ev.BarRevised(frame=_bar_frame(), reason="late", timestamp=TS),
        ev.CapitalReserved: lambda: ev.CapitalReserved(reservation=res, timestamp=TS),
        ev.ReservationDispatched: lambda: ev.ReservationDispatched(reservation=res, timestamp=TS),
        ev.ReservationWorking: lambda: ev.ReservationWorking(reservation=res, timestamp=TS),
        ev.ReservationUncertain: lambda: ev.ReservationUncertain(reservation=res, timestamp=TS),
        ev.ReservationReleased: lambda: ev.ReservationReleased(
            reservation=dataclasses.replace(res, state=ReservationState.RELEASED,
                                            remaining_quantity=D("0")), timestamp=TS),
        ev.DayAdvanced: lambda: ev.DayAdvanced(
            from_state=DayState.PRE_OPEN, to_state=DayState.OPEN,
            trading_day=TS.date(), reason="open", timestamp=TS),
        ev.DayTransitionBlocked: lambda: ev.DayTransitionBlocked(
            from_state=DayState.OPEN, to_state=DayState.CLOSED,
            reason="open_orders", timestamp=TS),
        ev.ProposalCreated: lambda: ev.ProposalCreated(
            proposal_id="p1", idempotency_key="k1", kind="plain", request=_request(),
            source="chat", expires_at=TS, candidate_id="c1", timestamp=TS),
        ev.ProposalConfirmed: lambda: ev.ProposalConfirmed(
            proposal_id="p1", idempotency_key="k1", order_id="o-1", status="ACK", timestamp=TS),
        ev.ProposalExpired: lambda: ev.ProposalExpired(
            proposal_id="p1", idempotency_key="k1", expires_at=TS, timestamp=TS),
        ev.ProposalUncertain: lambda: ev.ProposalUncertain(
            proposal_id="p1", idempotency_key="k1", detail="timeout", timestamp=TS),
        ev.PlanPromotionRequested: lambda: ev.PlanPromotionRequested(
            plan_id="pl", spec_hash="h", from_stage="validated", to_stage="paper",
            requested_by="ai", timestamp=TS),
        ev.PlanPromotionConfirmed: lambda: ev.PlanPromotionConfirmed(
            plan_id="pl", spec_hash="h", from_stage="validated", to_stage="paper",
            requested_by="ai", confirmed_by="owner", timestamp=TS),
        ev.ScreenEvaluated: lambda: ev.ScreenEvaluated(
            run_id="run-1", spec_hash="h", universe_count=3, screened_count=2,
            spec_present=True, timestamp=TS),
        ev.ScanCompleted: lambda: ev.ScanCompleted(
            run_id="run-1", spec_hash="h", candidate_count=2, bindings_count=2,
            spec_present=False, timestamp=TS),
        ev.EconomicCorrectionRecorded: lambda: ev.EconomicCorrectionRecorded(
            correction=EconomicCorrection(
                correction_id="c1", account_scope="a", snapshot_ref="s",
                expected_projection_sequence=1,
                position_changes=(PositionChange(instrument_id="NSE:RELIANCE",
                                                 quantity_delta=D("1"), marked_price=D("2")),),
                cash_change=Money(D("3")), reason="r", approval_ref="ap", created_at=TS),
            timestamp=TS),
    }


def _all_subclasses(cls):
    for sub in cls.__subclasses__():
        # slots=True leaves the pre-slots original class alive as a subclass
        if getattr(ev, sub.__name__, None) is sub:
            yield sub
        yield from _all_subclasses(sub)


def _norm(e):
    if isinstance(e, ev.ErrorOccurred):  # exceptions compare by identity
        return (type(e), type(e.error), e.error.args, e.timestamp)
    return e


def test_factory_covers_every_domain_event_subclass():
    assert set(_factories()) == set(_all_subclasses(ev.DomainEvent))


@pytest.mark.parametrize(
    "cls", sorted(_factories(), key=lambda c: c.__name__), ids=lambda c: c.__name__
)
def test_every_event_appends_and_replays_equal(cls):
    original = _factories()[cls]()
    store = SQLiteEventStore(":memory:")
    store.append(original)
    replayed = list(store.replay(cls.stream))
    assert [_norm(e) for e in replayed] == [_norm(original)]

"""Order lifecycle FSM — manages order state transitions."""

from __future__ import annotations

import logging
from contextlib import nullcontext
from dataclasses import replace

from tradex_domain.enums import OrderStatus
from tradex_domain.execution import Fill, Order
from tradex_domain.value_objects import OrderId, Quantity

from tradex_execution.trading_cache import TradingCache

log = logging.getLogger(__name__)


class OrderManager:
    """Manages order lifecycle transitions and keeps the cache in sync."""

    def __init__(self, cache: TradingCache) -> None:
        self._cache = cache

    def on_order_created(self, order: Order) -> None:
        """Cache a newly created order (status NEW)."""
        log.info("Order %s: NEW (created)", order.order_id)
        # Read and write under the order lock: a fill landing between the two
        # would otherwise be overwritten by this stale ACK snapshot.
        order_lock = getattr(self._cache, "order_lock", None)
        with order_lock(order.order_id) if callable(order_lock) else nullcontext():
            existing = self._cache.get_order(order.order_id.value)
            if (
                existing is not None
                and existing.filled_quantity.value > order.filled_quantity.value
            ):
                # An inbound fill landed before submit cached its ACK snapshot
                # (fast venue, slow local path). Never regress filled state:
                # the fill is real execution history, the ACK snapshot is stale.
                status = existing.status
                if (
                    status is OrderStatus.FILLED
                    and existing.filled_quantity.value < order.quantity.value
                ):
                    # The placeholder for an unknown order is FILLED at the
                    # fill's own size. Against the real quantity it is a
                    # partial: FILLED here made the live remainder impossible
                    # to cancel, by hand or by the kill switch.
                    status = OrderStatus.PARTIALLY_FILLED
                merged = replace(
                    order,
                    status=status,
                    filled_quantity=existing.filled_quantity,
                )
                log.info(
                    "Order %s: created-cache kept inbound fill (filled=%s, status=%s)",
                    order.order_id,
                    existing.filled_quantity.value,
                    status,
                )
                self._cache.update_order(merged)
                return
            self._cache.update_order(order)

    def on_order_ack(self, order: Order) -> None:
        """Transition order to ACK and update cache."""
        old_status = order.status
        acked = order.transition_to(OrderStatus.ACK)
        log.info("Order %s: %s -> %s", order.order_id, old_status, OrderStatus.ACK)
        self._cache.update_order(acked)

    def on_order_filled(self, order: Order, fill: Fill) -> Order:
        """Transition order to FILLED, update filled_quantity, and cache."""
        old_status = order.status
        remaining = order.quantity.value - order.filled_quantity.value
        delta = min(fill.quantity.value, remaining)
        if delta < fill.quantity.value:
            log.warning(
                "overfill clamped %s -> %s for %s",
                fill.quantity.value, delta, order.order_id,
            )
            fill = replace(fill, quantity=Quantity(value=delta))
        new_filled = Quantity(
            value=order.filled_quantity.value + delta
        )
        # A cancelled order can still receive late venue fills. Book the
        # quantity (it is real execution history) but do NOT reopen it: the
        # venue already settled it as cancelled, so its status stays CANCELLED
        # rather than transitioning back to PARTIALLY_FILLED. Without this the
        # live book reopens while recovery keeps it cancelled — a permanent
        # live/replay divergence.
        if order.status is OrderStatus.CANCELLED:
            filled_order = replace(order, filled_quantity=new_filled)
            self._cache.update_order(filled_order)
            log.info(
                "Order %s: CANCELLED (late fill, filled=%s)",
                order.order_id, new_filled.value,
            )
            return filled_order
        new_status = (
            OrderStatus.FILLED
            if new_filled.value >= order.quantity.value
            else OrderStatus.PARTIALLY_FILLED
        )
        # A fill advances filled_quantity; it does not always advance status.
        # A repeated partial, or a duplicate full fill re-delivered by the
        # venue, leaves the status unchanged — that is a fill application, not
        # a transition, so the FSM must not be asked to re-enter its own state
        # (FILLED/PARTIALLY_FILLED have no outgoing edge by design). Bypassing
        # transition_to here only when the status is identical keeps the FSM
        # strict for real transitions while making fill application idempotent.
        if new_status is order.status:
            filled_order = replace(order, filled_quantity=new_filled)
        else:
            filled_order = order.transition_to(new_status, filled_quantity=new_filled)
        self._cache.update_order(filled_order)
        log.info("Order %s: %s -> %s", order.order_id, old_status, new_status)
        return filled_order

    def on_order_cancelled(self, order: Order) -> None:
        """Transition order to CANCELLED and update cache."""
        old_status = order.status
        cancelled = order.transition_to(OrderStatus.CANCELLED)
        log.info("Order %s: %s -> %s", order.order_id, old_status, OrderStatus.CANCELLED)
        self._cache.update_order(cancelled)

    def on_order_rejected(self, order: Order, reason: str) -> None:
        """Transition order to REJECTED and update cache."""
        old_status = order.status
        rejected = order.transition_to(OrderStatus.REJECTED)
        log.info(
            "Order %s: %s -> %s (reason: %s)",
            order.order_id, old_status, OrderStatus.REJECTED, reason,
        )
        self._cache.update_order(rejected)

    def get_order(self, order_id: OrderId) -> Order | None:
        """Look up an order by ID."""
        oid = order_id.value if isinstance(order_id, OrderId) else str(order_id)
        return self._cache.get_order(oid)

    def upsert(self, order: Order) -> None:
        """Insert or update an order in the cache."""
        self._cache.update_order(order)

    def apply_unknown(self, order: Order) -> None:
        """Force-write an order with UNKNOWN status (for reconciliation)."""
        self._cache.update_order(order)
        log.info("Order %s: force-written with status %s", order.order_id, order.status)


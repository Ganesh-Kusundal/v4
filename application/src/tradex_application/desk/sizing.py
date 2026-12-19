"""``plan_position`` — port of ``calculatePositionPlan`` (intradayEdge.ts:339).

Fees come only from ``tradex_execution.fees`` schedules. Result carries
``fee_schedule='unverified'`` until the schedule evidence (T13) lands.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal

from tradex_domain.enums import OrderSide, PositionSide, ProductType
from tradex_domain.risk_budget import RiskLimits
from tradex_execution.fees import schedule_for

from tradex_application.desk._num import round_to_tick, to_fixed
from tradex_application.desk.types import Candidate


@dataclass(frozen=True, slots=True)
class PositionPlan:
    total_capital: float
    max_risk_pct: float
    max_risk_amount: float
    planned_entry: float
    planned_stop_loss: float
    planned_target: float | None
    side: str
    product_mode: str
    tick_size: float
    risk_per_share: float
    calculated_quantity: int
    capital_deployed: float
    capital_allocation_pct: float
    margin_required: float
    margin_multiple: int
    estimated_charges: float
    breakeven_move_pct: float
    fees_at_stop: float
    fees_at_target: float | None
    breakeven_price: float | None
    net_reward_ratio: float | None
    key_levels_note: str
    fee_schedule: str = "unverified"


def round_trip_fees(side: str, entry: float, exit_: float, qty: int, product: str) -> float:
    """Entry leg + exit leg from the one schedule table (Node ``priceRoundTrip``)."""
    sched = schedule_for(ProductType.DELIVERY if product == "CNC" else ProductType.INTRADAY)
    entry_side, exit_side = (
        (OrderSide.BUY, OrderSide.SELL)
        if side == PositionSide.LONG
        else (OrderSide.SELL, OrderSide.BUY)
    )
    total = Decimal(0)
    for s, px in ((entry_side, entry), (exit_side, exit_)):
        if qty > 0 and px > 0:
            total += sched.breakdown(side=s, price=Decimal(str(px)), quantity=Decimal(qty)).total
    return float(total)


def _finite(x: float, default: float) -> float:
    return x if math.isfinite(x) else default


def plan_position(candidate: Candidate, limits: RiskLimits) -> PositionPlan:
    capital = max(0.0, _finite(candidate.total_capital, 0.0))
    risk_pct = max(0.1, min(10.0, _finite(candidate.max_risk_pct, 1.0)))
    tick = (
        candidate.tick_size
        if math.isfinite(candidate.tick_size) and candidate.tick_size > 0
        else 0.05
    )
    entry = max(
        0.05,
        round_to_tick(candidate.planned_entry, tick)
        if math.isfinite(candidate.planned_entry)
        else 0.05,
    )
    sl = max(
        0.0,
        round_to_tick(candidate.planned_stop_loss, tick)
        if math.isfinite(candidate.planned_stop_loss)
        else 0.0,
    )
    product = "CNC" if candidate.product_mode == "CNC" else "MIS"
    margin_multiple = 5 if product == "MIS" else 1
    side = PositionSide.SHORT if candidate.side == PositionSide.SHORT else PositionSide.LONG
    t = candidate.planned_target
    target = round_to_tick(t, tick) if t is not None and math.isfinite(t) and t > 0 else None

    max_risk = to_fixed(capital * risk_pct / 100, 2)
    rps = to_fixed(abs(entry - sl), 2)

    def fees_at_stop(q: int) -> float:
        return round_trip_fees(side, entry, sl, q, product) if q > 0 and sl > 0 else 0.0

    # Net of fees at the stop: shrink 5% steps (min 1) until risk + fees fits the budget.
    qty = math.floor(max_risk / rps) if rps > 0 else 0
    while qty > 0:
        if qty * rps + fees_at_stop(qty) <= max_risk + 1e-9:
            break
        qty = max(0, qty - max(1, math.floor(qty * 0.05)))

    # Session limit: a single order may not exceed max_order_value (shrinking only lowers risk).
    cap = math.floor(limits.max_order_value / Decimal(str(entry)))
    qty = min(qty, int(cap))

    f_stop = fees_at_stop(qty)
    f_target = (
        round_trip_fees(side, entry, target, qty, product)
        if target is not None and qty > 0
        else None
    )
    deployed = to_fixed(qty * entry, 2)
    margin = to_fixed(deployed / margin_multiple, 2)
    alloc = to_fixed(margin / capital * 100, 1) if capital > 0 else 0.0
    charges = (
        round_trip_fees(side, entry, target if target is not None else entry, qty, product)
        if qty > 0
        else 0.0
    )
    be_move = to_fixed(charges / (qty * entry) * 100, 3) if qty > 0 and entry > 0 else 0.0

    be_price = None
    if qty > 0:
        per_share = (f_target if f_target is not None else f_stop) / qty
        be_price = to_fixed(
            entry + per_share if side == PositionSide.LONG else entry - per_share, 2
        )

    nrr = None
    if target is not None and rps > 0 and qty > 0:
        net = abs(target - entry) * qty - charges
        nrr = to_fixed(net / (rps * qty), 2)

    return PositionPlan(
        total_capital=capital,
        max_risk_pct=risk_pct,
        max_risk_amount=max_risk,
        planned_entry=entry,
        planned_stop_loss=sl,
        planned_target=target,
        side=side,
        product_mode=product,
        tick_size=tick,
        risk_per_share=rps,
        calculated_quantity=qty,
        capital_deployed=deployed,
        capital_allocation_pct=alloc,
        margin_required=margin,
        margin_multiple=margin_multiple,
        estimated_charges=charges,
        breakeven_move_pct=be_move,
        fees_at_stop=to_fixed(f_stop, 2),
        fees_at_target=f_target,
        breakeven_price=be_price,
        net_reward_ratio=nrr,
        key_levels_note=candidate.key_levels_note,
    )

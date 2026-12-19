"""Round trips: the one pairing of fills into closed trades (W2A T1).

A **round trip** is the fill sequence that takes a position to zero or through
it: the entry, scale-ins averaged into the entry price, and the fills that
reduce it. A partial exit belongs to the trip it reduces; a fill that
overshoots zero completes the trip and opens the opposite side from its
remainder. One position per instrument.

Pure Decimal math, no rounding: ``sum(net_pnl)`` over closed trips equals the
signed cash flow of the matched quantity net of fees (to Decimal precision), so
the pairing can be property-tested against the fills it came from.

MAE/MFE excursions need bars and are deliberately not part of this signature.
The analytics copy (``_round_trips``) coexists until its owner switches to this.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from tradex_domain.enums import OrderSide, PositionSide
from tradex_domain.execution import Fill


@dataclass(frozen=True, slots=True)
class Trade:
    """One closed round trip."""

    symbol: str
    side: PositionSide  # LONG | SHORT
    quantity: Decimal
    entry_time: datetime
    entry_price: Decimal
    exit_time: datetime
    exit_price: Decimal
    gross_pnl: Decimal
    costs: Decimal
    net_pnl: Decimal
    holding_period: timedelta

    @property
    def is_win(self) -> bool:
        return self.net_pnl > 0


@dataclass(slots=True)
class _Open:
    qty: Decimal  # signed: > 0 long, < 0 short
    avg: Decimal
    since: datetime
    closed_qty: Decimal = Decimal(0)
    closed_notional: Decimal = Decimal(0)
    realized: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)


def _fee(fill: Fill) -> Decimal:
    return fill.fees.amount if fill.fees is not None else Decimal(0)


def pair_round_trips(fills: Iterable[Fill]) -> list[Trade]:
    """Pair *fills* into closed round trips, oldest fill first.

    Fills are ordered by ``timestamp`` (stable, so equal stamps keep input
    order). An open position at the end produces no trade. A fill's fee is
    charged to the trip it closes; a fill that both closes and reopens splits
    its fee pro rata by quantity.
    """
    open_by: dict[str, _Open] = {}
    trips: list[Trade] = []
    for fill in sorted(fills, key=lambda f: f.timestamp):
        qty = fill.quantity.value
        price = fill.price.value
        if qty == 0:
            continue
        key = str(fill.instrument.instrument_id)
        signed = qty if fill.side == OrderSide.BUY else -qty
        fee = _fee(fill)
        lot = open_by.get(key)

        if lot is None:
            open_by[key] = _Open(signed, price, fill.timestamp, fees=fee)
            continue
        if (lot.qty > 0) == (signed > 0):
            total = abs(lot.qty) + qty
            lot.avg = (lot.avg * abs(lot.qty) + price * qty) / total
            lot.qty += signed
            lot.fees += fee
            continue

        matched = min(abs(lot.qty), qty)
        long_side = lot.qty > 0
        lot.realized += (price - lot.avg) * matched if long_side else (lot.avg - price) * matched
        lot.closed_qty += matched
        lot.closed_notional += price * matched
        lot.qty += -matched if long_side else matched
        remainder = qty - matched
        closing_fee = fee * matched / qty
        lot.fees += closing_fee
        if lot.qty == 0:
            trips.append(_trade(key, long_side, lot, fill.timestamp))
            del open_by[key]
            if remainder > 0:
                open_by[key] = _Open(
                    remainder if signed > 0 else -remainder,
                    price,
                    fill.timestamp,
                    fees=fee - closing_fee,
                )
    return trips


def _trade(symbol: str, long_side: bool, lot: _Open, exit_time: datetime) -> Trade:
    return Trade(
        symbol=symbol,
        side=PositionSide.LONG if long_side else PositionSide.SHORT,
        quantity=lot.closed_qty,
        entry_time=lot.since,
        entry_price=lot.avg,
        exit_time=exit_time,
        exit_price=lot.closed_notional / lot.closed_qty,
        gross_pnl=lot.realized,
        costs=lot.fees,
        net_pnl=lot.realized - lot.fees,
        holding_period=exit_time - lot.since,
    )


__all__ = ["Trade", "pair_round_trips"]

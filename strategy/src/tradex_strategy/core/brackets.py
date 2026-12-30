"""Protective levels a strategy declares on its signal, as order legs.

**Where a level belongs.** A stop is a property of the *decision*, not of the
fill pipeline: only the strategy knows why the trade exists and where it stops
being right. So the strategy declares it on the signal it emits, in
``Signal.metadata``, and the engine carries it onto the order. One declaration
then reaches every execution path, because they all build their request here:
the backtest's ``next_open`` queue, live's ``signal_close`` submit, and the
recording-only bridge in ``replay/backtest.py``.

**The contract.** ``metadata['stop_loss_price']`` and
``metadata['target_price']`` — the same names and units ``OrderRequest`` uses, so
nothing has to be translated between the signal and the order. Values may be
``Price``, ``Decimal``, ``int``, ``float`` or a numeric string; a value that is
none of those is dropped with a warning rather than crashing a run, because a
strategy's arithmetic on a thin bar can produce ``None`` or ``NaN`` and the
engine must not die on it.

**A stop may stand alone; a target may not.** A lone stop rides on a plain
``OrderRequest``: backtest and paper simulate it, and live refuses it
(``BrokerFillSource``) because a plain order's adapter would silently discard
it. A lone target protects nothing and is dropped loudly.

**Geometry is checked against the fill price, not the signal price.** With
``next_open`` the order fills at the *following* bar's open, which can gap past
the declared target. By default (``strict_brackets``) ``DecisionPipeline``
refuses and logs such an entry, in every mode, before it gets here; a
``reduce_only`` exit is never refused for its levels. With strict mode off, the
wrong-side level is dropped and logged and the order goes unprotected. Every
dropped level is logged, never silently applied.

**What a backtest fills.** A stop needs no target. A triggered stop fills, by
default (``execution_policy="ohlc"``), at the open if the bar opened past it,
otherwise at the stop less 25 bps and never outside the bar; ``"stress"`` takes
the bar's worst price. With tick exits, each bar is four modelled prices, not a
recorded tape, and under ``ohlc`` a triggered stop fills at the price that
crossed it, with no further slip. A target fills at its level; it does better
only when a bar opens past it.
"""

from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation
from typing import Any, Final, TypedDict

from tradex_domain.enums import OrderSide, OrderType
from tradex_domain.execution import BracketOrderRequest, OrderRequest
from tradex_domain.protective import is_valid_bracket as _domain_is_valid_bracket
from tradex_domain.protective import is_valid_stop
from tradex_domain.value_objects import CorrelationId, Price, Quantity

log = logging.getLogger(__name__)

#: Metadata keys, identical to the ``OrderRequest`` fields they feed.
STOP_KEY: Final = "stop_loss_price"
TARGET_KEY: Final = "target_price"
#: ``Signal.metadata`` flag: this signal closes a position and must never open
#: one. The sizer refuses it when there is nothing on the other side to reduce.
REDUCE_ONLY_KEY: Final = "reduce_only"
TRAILING_KEY: Final = "trailing_jump"


class _ProtectiveLegs(TypedDict, total=False):
    """The protective keyword arguments carried into an order constructor.

    ``protective_request`` builds this dict and splats it as ``**legs`` into
    either ``OrderRequest`` or ``BracketOrderRequest``. Typing it as a
    ``TypedDict`` over the three known ``Price``-typed fields — rather than a
    bare ``dict[str, Price]`` — tells mypy the only keys it can carry are
    ``stop_loss_price``, ``target_price`` and ``trailing_jump``. As a bare dict,
    mypy has to assume ``**legs`` might supply *any* keyword (so a ``Price``
    against ``time_in_force``/``product_type``/``quantity`` is a type error).
    The two request classes declare all of these fields as ``Price | None``, so
    the splat is genuinely type-correct; the TypedDict just makes that visible.
    """

    stop_loss_price: Price
    target_price: Price
    trailing_jump: Price


def _as_price(value: Any, key: str) -> Price | None:
    """Normalise a declared level to a ``Price``, or ``None`` if unusable.

    ``NaN``/``inf`` are rejected rather than converted: a non-finite level makes
    every later comparison silently false, which is precisely the failure a
    protective level must not have.
    """
    if value is None:
        return None
    raw: Any = value.value if isinstance(value, Price) else value
    try:
        amount = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        log.warning("signal declared %s=%r, which is not a number; ignoring", key, value)
        return None
    if not amount.is_finite():
        log.warning("signal declared %s=%r, which is not finite; ignoring", key, value)
        return None
    if amount <= 0:
        log.warning("signal declared %s=%r, which is not a price; ignoring", key, value)
        return None
    return Price(value=amount)


def declared_levels(metadata: Any) -> tuple[Price | None, Price | None]:
    """Read ``(stop, target)`` off a signal's metadata. Either may be ``None``."""
    if not isinstance(metadata, dict):
        return (None, None)
    return (
        _as_price(metadata.get(STOP_KEY), STOP_KEY),
        _as_price(metadata.get(TARGET_KEY), TARGET_KEY),
    )


def signal_levels(signal: Any) -> tuple[Price | None, Price | None]:
    """``(stop, target)`` a signal declares: typed ``Signal.bracket`` first.

    shortcut: falls back to the deprecated metadata price keys (W2A keeps them
    readable one wave); delete the fallback with the last metadata writer.
    """
    bracket = getattr(signal, "bracket", None)
    if bracket is not None:
        return (bracket.stop, bracket.target)
    return declared_levels(getattr(signal, "metadata", None))


def is_valid_bracket(side: OrderSide, entry: Price, stop: Price, target: Price) -> bool:
    """Whether the pair protects *entry* on the side being traded.

    The definition lives in ``tradex_domain.protective`` (the one rule every
    reader shares — execution's fill model included); this name stays public
    (REF-14) because existing callers import it from here.
    """
    return _domain_is_valid_bracket(side, entry, stop, target)


def protective_request(
    *,
    signal: Any,
    entry: Price,
    quantity: Quantity,
    correlation_id: CorrelationId | None = None,
    tag: str | None = None,
    strategy_id: str | None = None,
    reference_timestamp: Any = None,
    order_type: OrderType = OrderType.MARKET,
) -> OrderRequest:
    """Build the order for *signal*, carrying its declared protective levels.

    Returns a ``BracketOrderRequest`` when the signal declared a usable,
    side-valid pair, and a plain ``OrderRequest`` otherwise — carrying
    ``stop_loss_price`` for a lone side-valid stop. A ``reduce_only`` signal
    carries no leg. A wrong-side level is dropped here; with ``strict_brackets``
    (the default) ``DecisionPipeline`` has already refused that entry.
    """
    stop, target = signal_levels(signal)
    metadata = getattr(signal, "metadata", None)
    bracket = getattr(signal, "bracket", None)
    trailing = (
        bracket.trail
        if bracket is not None and bracket.trail is not None
        else _as_price(metadata.get(TRAILING_KEY), TRAILING_KEY)
        if isinstance(metadata, dict)
        else None
    )
    # An exit protects nothing, and live would refuse it for carrying a leg.
    if isinstance(metadata, dict) and metadata.get(REDUCE_ONLY_KEY):
        if any(level is not None for level in (stop, target, trailing)):
            log.info(
                "signal %r is reduce_only; its protective levels are dropped",
                getattr(signal, "reason", "") or "?",
            )
        stop = target = trailing = None
    legs: _ProtectiveLegs = {}
    if stop is not None and target is not None:
        if is_valid_bracket(signal.direction, entry, stop, target):
            legs = {STOP_KEY: stop, TARGET_KEY: target}
            if trailing is not None:
                legs[TRAILING_KEY] = trailing
        else:
            # Documented contract (CLAUDE.md): an invalid pair degrades to an
            # unprotected order rather than raising mid-run — a strategy
            # declaration mistake must not discard a whole backtest or silently
            # drop a live order. Loud, because a missing bracket is a real loss
            # of protection.
            log.warning(
                "signal %r declared protective levels that do not bracket the entry "
                "(%s=%s, entry=%s, %s=%s); submitting unprotected",
                getattr(signal, "reason", "") or "?",
                STOP_KEY, stop.value, entry.value, TARGET_KEY, target.value,
            )
    elif stop is not None:
        if is_valid_stop(signal.direction, entry, stop):
            legs = {STOP_KEY: stop}
        else:
            log.warning(
                "signal %r declared a stop on the wrong side of the entry "
                "(%s=%s, entry=%s); submitting unprotected",
                getattr(signal, "reason", "") or "?", STOP_KEY, stop.value, entry.value,
            )
    elif target is not None:
        log.warning(
            "signal declared only a target (%s=%s); a target without a stop is dropped",
            TARGET_KEY, target.value,
        )

    # A trailing stop rides on a plain OrderRequest too (no bracket required):
    # the backtest trails it from the entry price when no initial stop exists.
    use_bracket = STOP_KEY in legs and TARGET_KEY in legs
    if trailing is not None and TRAILING_KEY not in legs:
        legs[TRAILING_KEY] = trailing

    cls = BracketOrderRequest if use_bracket else OrderRequest
    return cls(
        instrument=signal.instrument,
        side=signal.direction,
        order_type=order_type,
        quantity=quantity,
        price=entry,
        correlation_id=correlation_id,
        tag=tag,
        strategy_id=strategy_id,
        reference_timestamp=reference_timestamp,
        **legs,
    )



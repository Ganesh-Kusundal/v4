"""Pure decision pipeline: signal + price -> sized, protected OrderRequest."""

from __future__ import annotations

import logging
from typing import Any

from tradex_domain.execution import OrderRequest
from tradex_domain.protective import is_valid_stop
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price

from tradex_strategy.core.brackets import (
    REDUCE_ONLY_KEY,
    is_valid_bracket,
    protective_request,
    signal_levels,
)
from tradex_strategy.core.sizing import PositionSizer

log = logging.getLogger(__name__)


class DecisionPipeline:
    """Encapsulates the signal -> sizing -> protection -> order decision.

    The engine keeps the orchestration (defer, flush, correlation ids,
    submit) and delegates the decision here, so the decision is independently
    testable and the engine is purely an orchestrator. This is a parity
    extraction: the pipeline produces the same OrderRequest the engine's
    inline path produced.
    """

    def __init__(self, sizer: PositionSizer, *, strict_brackets: bool = True) -> None:
        self._sizer = sizer
        self._strict_brackets = strict_brackets

    def build_request(
        self,
        signal: Signal,
        entry_price: Price,
        strategy_id: str,
        *,
        correlation_id: Any = None,
        tag: str | None = None,
        reference_timestamp: Any = None,
    ) -> OrderRequest | None:
        decision = self._sizer.size(signal, reference_price=entry_price)
        if decision.quantity is None:
            log.error(
                "%s: refused to size %s — %s",
                strategy_id, getattr(signal, "reason", ""), decision.reason,
            )
            return None
        stop, target = signal_levels(signal)
        # An exit is never refused over its own levels; they are dropped anyway.
        if (
            self._strict_brackets
            and not signal.metadata.get(REDUCE_ONLY_KEY)
            and (stop is not None or target is not None)
        ):
            refusal = None
            if stop is None:
                refusal = "no_usable_stop"
            elif not is_valid_stop(signal.direction, entry_price, stop):
                refusal = "gap_through_stop"
            elif target is not None and not is_valid_bracket(
                signal.direction, entry_price, stop, target
            ):
                refusal = "target_behind_entry"
            if refusal is not None:
                log.warning(
                    "%s: refused %s — %s (side=%s, entry=%s, stop=%s, target=%s)",
                    strategy_id,
                    getattr(signal, "reason", ""),
                    refusal,
                    signal.direction,
                    entry_price.value,
                    stop.value if stop is not None else None,
                    target.value if target is not None else None,
                )
                return None
        log.info(
            "%s: sized %s to %s (%s)", strategy_id,
            getattr(signal, "reason", ""), decision.quantity, decision.reason,
        )
        return protective_request(
            signal=signal,
            entry=entry_price,
            quantity=decision.quantity,
            correlation_id=correlation_id,
            tag=tag,
            strategy_id=strategy_id,
            reference_timestamp=reference_timestamp,
        )

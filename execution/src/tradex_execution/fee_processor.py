"""Fee computation — extracted from ExecutionEngine.

Owns the brokerage accrual state and the capped-brokerage calculation.

**Quote/commit split.** Quoting a fee and advancing the per-order
accrual are separate steps. ``quote_fee`` is pure: it prices *fill*
against the accrual as it stands and mutates nothing. ``commit_fee``
advances the accrual to the quoted figure, and the engine calls it only
once the fill has actually landed (durable append + booking), inside
the same ledger lock that serializes the door. The old
compute-and-advance-in-one-call ran at sites that precede any
confirmation the fill applies — before the inbound door's dedup check
and before both doors' durable appends — so a skipped duplicate or a
non-durable fill consumed per-order cap headroom it never used, and the
next genuine partial was undercharged.
"""

from __future__ import annotations

import threading
from decimal import Decimal
from typing import Any

from tradex_domain.execution import Fill


class FeeProcessor:
    """Computes per-fill fees with a capped-brokerage accrual.

    Parameters
    ----------
    fee_calculator:
        The engine's fee calculator. When ``None``, every fee is zero.
    """

    def __init__(self, fee_calculator: Any | None = None) -> None:
        self._fee_calculator = fee_calculator
        self._brokerage_accrued: dict[str, Decimal] = {}
        self._brokerage_lock = threading.Lock()

    @property
    def accrued(self) -> dict[str, Decimal]:
        """Per-order brokerage accrual read surface (H2: replay cannot re-derive it).

        A copy, not the live dict: returning the internal mapping let any
        holder zero an entry and reset the ₹20 cap mid-order. Retention is
        deliberate (replay reads completed orders back) — one Decimal per
        order is the accepted cost.
        """
        with self._brokerage_lock:
            return dict(self._brokerage_accrued)

    def _order_id(self, fill: Fill) -> str:
        return fill.order_id.value if hasattr(fill.order_id, "value") else str(fill.order_id)

    def quote_fee(self, fill: Fill) -> tuple[Decimal, Decimal]:
        """Price *fill* against the current accrual, mutating nothing.

        Returns ``(fee_amount, accrued_after)`` — the fee to charge for
        this fill and the accrual figure to commit if the fill lands
        (see :meth:`commit_fee`). The ₹20 per-order cap accrues across a
        partial-fill sequence, so replay cannot re-derive this from a
        single fill (H2); quoting twice against the same accrual yields
        the same pair, which is what makes a refused or duplicate fill
        free to re-quote.
        """
        if self._fee_calculator is None:
            return Decimal(0), Decimal(0)
        oid = self._order_id(fill)
        with self._brokerage_lock:
            accrued = self._brokerage_accrued.get(oid, Decimal(0))
            fee, new_accrued = self._fee_calculator.calculate_capped(
                fill, accrued,
            )
        return fee.amount, new_accrued

    def commit_fee(self, fill: Fill, accrued_after: Decimal) -> None:
        """Advance *fill*'s order accrual to a previously quoted figure.

        Monotonic: the accrual is a cumulative sum, so a commit never
        moves it backwards. Callers hold their door's ledger lock across
        quote → land → commit, which serializes same-order partials; the
        monotonic guard is the seatbelt for a lock-free interleaving,
        where keeping the larger figure at least never un-spends cap
        headroom already committed by the fill that landed first.
        """
        if self._fee_calculator is None:
            return
        oid = self._order_id(fill)
        with self._brokerage_lock:
            current = self._brokerage_accrued.get(oid, Decimal(0))
            if accrued_after > current:
                self._brokerage_accrued[oid] = accrued_after

    def compute_fee(self, fill: Fill) -> Decimal:
        """Quote *fill*'s fee and commit its accrual in one step.

        For the direct apply path only (``_apply_fee`` with no
        pre-computed amount), where the fee is debited immediately and
        there is no dedup/append between quote and application. The
        fill doors use :meth:`quote_fee`/:meth:`commit_fee` around
        their durable append instead.

        Separate from application so the charged amount is known *before* any
        state moves and can be persisted with the event. The ₹20 per-order cap
        accrues across a partial-fill sequence, so replay cannot re-derive this
        from a single fill (H2).
        """
        fee, accrued_after = self.quote_fee(fill)
        self.commit_fee(fill, accrued_after)
        return fee

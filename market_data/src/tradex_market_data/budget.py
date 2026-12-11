"""One per-request upstream budget, honoured before *every* attempt a fan-out makes.

Three paths make more than one upstream call inside a single request-pool task:
the Yahoo news search (one call per symbol), the external-id quote batch (one
call per instrument) and the history chunk loop (one call per window chunk). Each
of them bounded the loop *between* its units, so the last unit the window
permitted could still spend every attempt it owns -- ``query1`` and ``query2``,
each with the socket timeout of :func:`tradex_market_data.yahoo._urllib_transport` --
and the worker kept running after ``routes.deps._run`` had already answered 503
``request timed out``. That is the starvation channel this module closes: the
budget is what a request may spend, and it is checked at the place the call is
actually opened, not only at the place the loop turns.

The deadline travels as a context-local value rather than as an argument. The
adapters are reached through ``MarketDataRouter.call``, whose callback signature
is the broker interface (``get_quote(instrument)``, ``history(…, start, end)``),
and that interface is shared with the real brokers; a deadline parameter would
have to be added everywhere to bound one source. A request runs on one executor
thread from end to end, so the value set for a fan-out is visible to the adapter
it calls and to nobody else, and it is restored when the block exits even if the
fan-out raised.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass

#: Seconds one request may spend opening upstream calls before it must answer with
#: what it has. Sized against ``GatewayConfig.request_timeout`` (30 s) and the
#: 10 s socket timeout a single attempt can still take: because the budget is
#: checked before each attempt, the worst case is this many seconds plus the one
#: in-flight attempt, which stays inside the window the caller is waiting on.
#: Raising it past 20 s would let a request outlive its own deadline again.
REQUEST_BUDGET_SECONDS = 15.0


@dataclass(frozen=True)
class Budget:
    """The instant a request stops opening upstream calls, and what it was worth.

    *clock* is the one that produced *until*: a deadline measured on a different
    clock than the comparison is either always spent or never spent, so the pair
    travels together. Production callers use ``time.monotonic``; a test that
    advances time hands in the same fake clock the adapter reads.
    """

    until: float
    seconds: float
    clock: Callable[[], float]

    def spent(self) -> bool:
        return self.clock() >= self.until

    @property
    def retry_after(self) -> float:
        """The wait a refusal states: the whole window, not the sliver left of it."""
        return self.seconds


_CURRENT: ContextVar[Budget | None] = ContextVar("gateway_request_budget", default=None)


def current_budget() -> Budget | None:
    """The budget bound to this request, or ``None`` outside a fan-out."""
    return _CURRENT.get()


def spent() -> bool:
    """True when a bound budget is out of time; a request with no budget never is."""
    budget = _CURRENT.get()
    return budget is not None and budget.spent()


@contextmanager
def request_budget(seconds: float, clock: Callable[[], float]) -> Iterator[Budget]:
    """Bound a deadline for the upstream calls made inside the block.

    Nested fan-outs are not a thing today (no bound path calls another), so an
    inner block simply replaces the outer deadline for its own calls and restores
    it on the way out.
    """
    budget = Budget(until=clock() + seconds, seconds=seconds, clock=clock)
    token: Token[Budget | None] = _CURRENT.set(budget)
    try:
        yield budget
    finally:
        _CURRENT.reset(token)

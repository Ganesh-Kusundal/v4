"""Missing-stream-backend error.

``StreamBackendMissing`` replaces the former ``NullStreamBackend`` sentinel.
Returning an inert backend (or ``None``) from a subscribe call made callers
believe they had a live feed when nothing was wired — the silent
non-subscription defect (issue 15). Every subscribe path now raises this
error instead, so a strategy can never believe it has a feed it does not
have. It subclasses ``BrokerUnavailableError`` because existing callers and
tests already pin that type.
"""

from __future__ import annotations

from tradex_domain.errors import BrokerUnavailableError


class StreamBackendMissing(BrokerUnavailableError):
    """No socket stream backend is bound for this adapter/client.

    Raised by ``subscribe_quotes`` / ``subscribe_depth`` (and by client
    stream-backend factories with no WS transport wired) instead of
    returning an inert subscription.
    """


__all__ = ["StreamBackendMissing"]

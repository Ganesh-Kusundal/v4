"""Socket budget registry: one entry per upstream *stream*, with a generation.

C11/C12 workstream, findings G7/G8/G14/G15 (T35).

Two facts drive this module. The first is the unit of the budget: the Dhan
adapter reuses one market-data socket for every quote instrument and lazily
opens a second, dedicated depth-20 socket, so a subscription count would report
27 sockets for 27 instruments. The unit here is therefore the stream backend
(``quotes`` / ``depth`` / ``greeks``), and a kind that binds no socket (greeks,
until an adapter implements ``subscribe_option_greeks``) costs zero while still
receiving a generation.

The second is why a generation exists at all. A broker backend keeps its handler
for the lifetime of the socket, so ``unsubscribe(sub)`` does not unbind it: the
hub's only fence today, ``broker_name != self._active``, cannot see a callback
from the *same* broker's previous stream. Every acquire hands out a strictly
increasing generation, and the handler captures the generation it was registered
under, so a superseded socket's late frame is dropped rather than published.

Scope: this registry only sees its own process. The limit that actually binds is
per account across processes, and nothing here pretends to observe a co-located
runtime's sockets -- ``snapshot`` states its scope instead of assuming it owns
the account.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: Streams that hold an upstream socket, per kind. ``greeks`` is zero because no
#: adapter implements ``subscribe_option_greeks`` today: the hub believes the
#: subscription is live, and it rides the quote socket.
DEFAULT_SOCKET_COSTS: dict[str, int] = {"quotes": 1, "depth": 1, "greeks": 0}

#: Only cited limits are enforced. Dhan documents five concurrent market-data
#: streams per account and answers a sixth with code 805 by dropping the oldest,
#: which is why the gateway refuses locally instead of letting the provider
#: clobber the quote feed. Upstox's provider figure is unconfirmed, so it is
#: reported as unenforced rather than borrowing Dhan's number.
DEFAULT_STREAM_LIMITS: dict[str, int | None] = {"dhan": 5}

#: An unknown kind is charged as if it binds a socket: over-counting is visible
#: as an early refusal, under-counting is silent socket exhaustion.
UNKNOWN_KIND_COST = 1


@dataclass(frozen=True)
class Connection:
    """One acquired stream. ``generation`` is the fencing token handlers carry."""

    broker: str
    kind: str
    generation: int
    sockets: int


class ConnectionManager:
    def __init__(
        self,
        *,
        brokers: Iterable[str] = (),
        limits: Mapping[str, int | None] | None = None,
        costs: Mapping[str, int] | None = None,
    ) -> None:
        self._limits: dict[str, int | None] = dict(DEFAULT_STREAM_LIMITS)
        if limits:
            self._limits.update(limits)
        self._costs: dict[str, int] = dict(DEFAULT_SOCKET_COSTS)
        if costs:
            self._costs.update(costs)
        self._lock = threading.RLock()
        self._current: dict[tuple[str, str], Connection] = {}
        self._refused: dict[str, int] = {}
        self._generation = 0
        for broker in brokers:
            self._refused.setdefault(broker, 0)

    def acquire(self, broker: str, kind: str) -> Connection | None:
        """Register a new stream, superseding whatever held this kind before.

        Close-before-open: the outgoing connection's sockets are credited before
        the limit is tested, so a reconnect storm on one kind never needs
        headroom it cannot have and never peaks at two.
        """
        cost = self._costs.get(kind, UNKNOWN_KIND_COST)
        with self._lock:
            previous = self._current.get((broker, kind))
            limit = self._limits.get(broker)
            occupied = self._in_use_locked(broker) - (previous.sockets if previous else 0)
            self._refused.setdefault(broker, 0)
            if limit is not None and occupied + cost > limit:
                self._refused[broker] += 1
                return None
            if previous is not None:
                del self._current[(broker, kind)]
            self._generation += 1
            connection = Connection(
                broker=broker, kind=kind, generation=self._generation, sockets=cost
            )
            self._current[(broker, kind)] = connection
            return connection

    def release(self, connection: Connection | None) -> None:
        """Give back a stream's sockets -- only if it is still the live one.

        Releasing a superseded generation must not under-count the socket the
        current connection still holds.
        """
        if connection is None:
            return
        with self._lock:
            if self._current.get((connection.broker, connection.kind)) is connection:
                del self._current[(connection.broker, connection.kind)]

    def is_current(self, connection: Connection | None) -> bool:
        """Would a callback carrying *connection* be from the live stream?

        ``None`` is unfenced: a code path that never acquired has no generation
        to invalidate, and treating it as stale would mute the feed.
        """
        if connection is None:
            return True
        with self._lock:
            return self._current.get((connection.broker, connection.kind)) is connection

    def in_use(self, broker: str) -> int:
        with self._lock:
            return self._in_use_locked(broker)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            brokers = set(self._refused) | {conn.broker for conn in self._current.values()}
            out: dict[str, Any] = {
                "scope": "this process only",
                "shared_account_caveat": True,
            }
            for broker in sorted(brokers):
                limit = self._limits.get(broker)
                out[broker] = {
                    "in_use": self._in_use_locked(broker),
                    "limit": limit,
                    "enforced": limit is not None,
                    "refused": self._refused.get(broker, 0),
                    "streams": {
                        kind: conn.generation
                        for (name, kind), conn in sorted(self._current.items())
                        if name == broker
                    },
                }
            return out

    def _in_use_locked(self, broker: str) -> int:
        return sum(conn.sockets for conn in self._current.values() if conn.broker == broker)


__all__ = ["Connection", "ConnectionManager", "DEFAULT_SOCKET_COSTS", "DEFAULT_STREAM_LIMITS"]

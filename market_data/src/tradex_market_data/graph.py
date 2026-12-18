"""The one market-data object graph for a session.

Boot builds this once over the session's broker; feed recovery, the HTTP
routes and the assistant's tools all read the same router, directory and
history service, so there is one set of broker health state and caches.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from tradex_market_data.config import GatewayConfig
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.history import HistoryService


@dataclass(frozen=True, slots=True)
class MarketGraph:
    config: GatewayConfig
    runtimes: dict[str, Any]
    directory: InstrumentDirectory
    router: MarketDataRouter
    history: HistoryService


#: Broker method -> the router capability whose order, health and budget
#: govern it. Anything not listed is not a data call and goes to one broker.
_CAPABILITY = {
    "get_quote": "quotes",
    "ltp": "quotes",
    "quote_batch": "quotes",
    "search": "instruments",
    "history": "history",
    "depth": "depth",
    "get_option_chain": "chain",
    "future_chain": "chain",
}


class FailoverBroker:
    """A broker-shaped front for the router: each data call goes to the
    capability's preferred broker and falls over to the next healthy one.

    Routes written against one broker (``broker.search``, ``.history`` ...)
    get every available broker without changing shape. Not for orders: only
    data methods are routed, the rest is read from *primary*.
    """

    def __init__(self, router: MarketDataRouter, primary: Any) -> None:
        self._router = router
        self._primary = primary

    def __getattr__(self, name: str) -> Any:
        capability = _CAPABILITY.get(name)
        if capability is None:
            return getattr(self._primary, name)

        def routed(*args: Any, **kwargs: Any) -> Any:
            return self._router.call(
                capability, lambda broker: getattr(broker, name)(*args, **kwargs)
            )[0]

        return routed


def build_market_graph(brokers: dict[str, Any]) -> MarketGraph:
    """Wrap already-booted *brokers* (name -> adapter, no second session) plus
    Yahoo. With several, the environment's per-capability primaries decide who
    is asked first and the rest are the failover order."""
    from tradex_market_data.yahoo import YahooConfig, build_yahoo_runtime

    names = [name.lower() for name in brokers]
    env = GatewayConfig.from_env()
    # Not ``validate()``d: that check is for the multi-broker gateway and
    # refuses ``paper``.
    ordered = (
        *(n for n in env.brokers if n in names),
        *(n for n in names if n not in env.brokers),
    )

    def primary(wanted: str) -> str:
        return wanted if wanted in names else ordered[0]

    config = replace(
        env,
        api_key=None,
        allow_anon=True,
        brokers=ordered,
        primary_live=primary(env.primary_live),
        primary_quotes=primary(env.primary_quotes),
        primary_history=primary(env.primary_history),
        primary_depth=primary(env.primary_depth),
        primary_chain=primary(env.primary_chain),
    )
    runtimes: dict[str, Any] = {
        name.lower(): BrokerRuntime(name.lower(), broker) for name, broker in brokers.items()
    }
    yahoo = build_yahoo_runtime(YahooConfig.from_env())
    if yahoo is not None:
        runtimes["yahoo"] = yahoo
    directory = InstrumentDirectory(runtimes)
    router = MarketDataRouter(config, runtimes)
    return MarketGraph(
        config=config,
        runtimes=runtimes,
        directory=directory,
        router=router,
        history=HistoryService(directory, router),
    )

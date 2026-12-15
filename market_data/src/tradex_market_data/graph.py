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


def build_market_graph(broker_name: str, broker: Any) -> MarketGraph:
    """Wrap an already-booted *broker* (no second session) plus Yahoo."""
    from tradex_market_data.yahoo import YahooConfig, build_yahoo_runtime

    name = broker_name.lower()
    # Tunables come from the environment; the broker set is this session's one
    # broker. Not ``validate()``d: that check is for the multi-broker gateway
    # and refuses ``paper``.
    config = replace(
        GatewayConfig.from_env(),
        api_key=None,
        allow_anon=True,
        brokers=(name,),
        primary_live=name,
        primary_quotes=name,
        primary_history=name,
        primary_depth=name,
        primary_chain=name,
    )
    runtimes: dict[str, Any] = {name: BrokerRuntime(name, broker)}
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
